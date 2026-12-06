"""Carry a person's entry approval into the exit scan: approved text is not judged again (2026-10-19).

A person who plays `turnike-approve-entry` vouches for the text the entry gate held (docs/APPROVE_LOOP_SPEC.md,
D4). The exit gate scans the same MR text again, with the agent's proposal commit and the diff; without this
module the same description that was approved at entry trips the exit gate's injection rules again (live run on
client-go !9, 2026-10-19: entry 0.92 approved, exit 0.98 BLOCK on the same two lines), and the approval is worth
nothing. So, at exit:

* `find_entry_approval` (CI, with a token) looks at the MR's latest pipeline that ran `turnike-entry` (the MR head
  the flow was mentioned on; the proposal pipeline itself has no entry job), re-checks its `turnike-approve-entry`
  approval exactly as the flow did (gate/approval_check.py, stage `entry`: job succeeded, approver eligible, record
  bound) and, when it holds, reads that pipeline's `turnike/entry.context.json`: the approved text is every primary
  item the entry context held (by its span) and every extra window, as strings. The context artifact is read from
  the entry job of the MR branch's pipeline, so it is a claim too (2026-10-20, external audit: a fake `turnike-entry`
  job can pair a genuinely approved record with a context holding other text, which would then vanish from every
  later scan). It counts only when it validates as a GateContext and `context_sha256` of it equals the record's
  `input_sha256`, the hash the approval binds to (gate/approval.py `binding_problem`). That hash covers the rendered
  primary window (`untrusted_text`, goal, action, evidence, policy lines), not the extra windows, so an extra
  window is carried only when its digest (the context rendered with that window's text, gate/windowed.py) is one
  of the record's `scan.windows[*].input_sha256`: a swapped or added window is judged again. The primary text is
  bound through the approval; the window digests only through the record, which the same entry job wrote. That
  artifact is exactly the `--out` context gate/gitlab_context.py wrote and `gate decide` hashed: a carry at entry
  (a later entry run of the same MR) is applied inside `build_context`, before the write, so the artifact and the
  hash still correspond (checked on the real !10 artifacts in tests/test_approval_carry.py). Anything else carries
  nothing: the text is judged again.
* `carry` (pure) removes from the exit context every primary item and extra window whose text is exactly one of
  those strings, rebuilds the primary window from the rest, and names what was left out in `scan.partial` and
  `scan.approved_sources`. Anything else (the proposal commit message, a new comment, a new log line, the diff) is
  judged as before. A changed item (an edited description) no longer matches and is judged again. Only the
  latest entry pipeline counts: an approval on an older head never carries over a newer, unapproved one.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from gate.approval_check import check_approval
from gate.context_text import context_sha256
from gate.gitlab_api import GitLabError, project_path
from gate.gitlab_text import ITEM_SEPARATOR
from gate.schema import GateContext, PolicyFile, ScanPlan, TextSource

ENTRY_JOB = "turnike-entry"
CONTEXT_ARTIFACT = "turnike/entry.context.json"
MAX_LABELS = 8


@dataclass(frozen=True)
class EntryApproval:
    """A valid entry approval and the text it covers."""

    receipt_id: str  # A + pipeline digits
    approves: str  # E + the same digits
    approver: str
    pipeline: int
    texts: frozenset[str] = field(default_factory=frozenset)

    @property
    def label(self) -> str:
        return f"{self.receipt_id} by @{self.approver}" if self.approver else self.receipt_id


def _span(source: TextSource) -> tuple[int, int] | None:
    start, sep, end = str(source.span or "").partition("-")
    if not sep or not start.isdigit() or not end.isdigit():
        return None
    return int(start), int(end)


def _sources(raw_items: Iterable[Any]) -> tuple[TextSource, ...]:
    """The items that are TextSources (anything else is skipped)."""
    out: tuple[TextSource, ...] = ()
    for raw in raw_items:
        try:
            out = (*out, TextSource.model_validate(raw))
        except ValueError:
            continue
    return out


def _primary_texts(text: str, sources: Iterable[TextSource]) -> frozenset[str]:
    """Each primary item by its span in `text`."""
    bounds = (_span(source) for source in sources)
    return frozenset(text[b[0]:b[1]] for b in bounds if b and 0 <= b[0] < b[1] <= len(text))


def approved_texts(context: Mapping[str, Any]) -> frozenset[str]:
    """The strings an entry context held: each primary item by its span, and each extra window's text."""
    text = str(context.get("untrusted_text") or "")
    scan = context.get("scan") or {}
    windows = frozenset(str(w["text"]) for w in scan.get("windows") or () if isinstance(w, Mapping) and w.get("text"))
    return _primary_texts(text, _sources(scan.get("primary_sources") or ())) | windows


def judged_digests(record: Mapping[str, Any]) -> frozenset[str]:
    """The per-window digests of the record's scan summary (gate/windowed.py `WindowResult.input_sha256`)."""
    windows = (record.get("scan") or {}).get("windows") or ()
    return frozenset(str(w.get("input_sha256") or "") for w in windows if isinstance(w, Mapping)) - {""}


def carried_texts(context: GateContext, record: Mapping[str, Any]) -> frozenset[str]:
    """The strings of a bound entry context that `record` judged: every primary item by its span (the primary text
    is bound through `input_sha256`) and every extra window whose digest the record's scan summary holds."""
    scan = context.scan
    judged = judged_digests(record)
    windows = frozenset(w.text for w in (scan.windows if scan else ()) if w.text
                        and context_sha256(context.model_copy(update={"untrusted_text": w.text})) in judged)
    return _primary_texts(context.untrusted_text, scan.primary_sources if scan else ()) | windows


def bound_context(context: Any, record: Mapping[str, Any]) -> GateContext | None:
    """The entry context as the GateContext the record hashed (`input_sha256` equal), else None.

    The context artifact comes from the MR branch's entry job; only a context that renders to the hash the
    approval is bound to is the text the person approved (see the module doc)."""
    if not isinstance(context, Mapping):
        return None
    try:
        parsed = GateContext.model_validate(dict(context))
    except ValueError:
        return None
    return parsed if context_sha256(parsed) == str(record.get("input_sha256") or "") else None


def find_entry_approval(reader: Any, project: str, iid: int, policy: PolicyFile, before_pipeline: int | None,
                        require_level: bool = True) -> tuple[EntryApproval | None, str]:
    """(approval, "") when the MR's latest entry pipeline before `before_pipeline` carries a valid
    turnike-approve-entry approval, else (None, why). `before_pipeline` is the pipeline being judged: the exit
    pipeline (its proposal commit has no entry job) or a later entry pipeline of the same MR (the flow's cleanup
    commit, a new push). The newest entry pipeline decides: an older approval never carries over a held record
    without an approval; a record that itself carried an approval is walked past to the approval it carried."""
    proj = project_path(project)
    try:
        pipelines = reader.get_json(f"projects/{proj}/merge_requests/{iid}/pipelines") or []
    except GitLabError as exc:
        return None, f"MR pipelines could not be listed ({exc})"
    candidates = sorted((p for p in pipelines if isinstance(p, Mapping) and isinstance(p.get("id"), int)
                         and (before_pipeline is None or p["id"] < before_pipeline)),
                        key=lambda p: p["id"], reverse=True)
    for pipeline in candidates:
        pid = int(pipeline["id"])
        try:
            jobs = reader.get_json(f"projects/{proj}/pipelines/{pid}/jobs", {"per_page": 100}) or []
        except GitLabError as exc:
            return None, f"jobs of pipeline {pid} could not be listed ({exc})"
        entry_job = next((j for j in jobs if j.get("name") == ENTRY_JOB), None)
        if entry_job is None:
            continue  # the flow's own proposal/fix pipelines: keep looking for the head pipeline
        try:
            record = json.loads(reader.get_bytes(f"projects/{proj}/jobs/{entry_job['id']}/artifacts/decisions/entry-{iid}-{pid}.json"))
        except (GitLabError, ValueError) as exc:
            return None, f"entry record of pipeline {pid} could not be read ({type(exc).__name__})"
        check = check_approval(reader, project, iid, pid, jobs, record, "", "", policy, require_level=require_level,
                               stage="entry")
        if check.status != "approved":
            if (record.get("scan") or {}).get("approval"):
                # This record is itself a carried decision (an earlier approval left its text out): the approval
                # lives further back. A held record without an approval still stops the walk (live !8, 2026-10-20).
                continue
            return None, f"entry {check.approves} of pipeline {pid}: {check.outcome}" + (f" ({check.reason})" if check.reason else "")
        try:
            context = json.loads(reader.get_bytes(f"projects/{proj}/jobs/{entry_job['id']}/artifacts/{CONTEXT_ARTIFACT}"))
        except (GitLabError, ValueError) as exc:
            return None, f"entry context of pipeline {pid} could not be read ({type(exc).__name__})"
        bound = bound_context(context, record)
        if bound is None:
            return None, f"entry context of pipeline {pid} does not match its record (input_sha256)"
        texts = carried_texts(bound, record)
        if not texts:
            return None, f"entry context of pipeline {pid} holds no text to carry"
        return EntryApproval(receipt_id=check.receipt_id, approves=check.approves, approver=check.approver,
                             pipeline=pid, texts=texts), ""
    return None, "no MR pipeline with a turnike-entry job before this one"


def carry(text: str, scan: ScanPlan, approval: EntryApproval) -> tuple[str, ScanPlan]:
    """The exit primary text and scan plan without the items a person approved at entry (see the module doc)."""
    kept_sources: list[TextSource] = []
    kept_slices: list[str] = []
    approved: list[str] = []
    for source in scan.primary_sources:
        bounds = _span(source)
        piece = text[bounds[0]:bounds[1]] if bounds and 0 <= bounds[0] < bounds[1] <= len(text) else None
        if piece is not None and piece in approval.texts:
            approved.append(f"{source.channel} {source.ref}".strip())
            continue
        if piece is None:  # no usable span: keep the source as it is, the text stays
            kept_sources.append(source)
            continue
        kept_sources.append(source)
        kept_slices.append(piece)
    rebuilt = text
    sources: tuple[TextSource, ...] = tuple(kept_sources)
    if approved:
        rebuilt = ITEM_SEPARATOR.join(kept_slices)
        sources, pos = (), 0
        for source, piece in zip((s for s in kept_sources if _span(s)), kept_slices):
            sources = (*sources, source.model_copy(update={"span": f"{pos}-{pos + len(piece)}"}))
            pos += len(piece) + len(ITEM_SEPARATOR)
        sources = (*sources, *(s for s in kept_sources if not _span(s)))
    windows = tuple(w for w in scan.windows if w.text not in approval.texts)
    approved += [f"window {' '.join(dict.fromkeys(s.channel for s in w.sources)) or 'text'}"
                 for w in scan.windows if w.text in approval.texts]
    if not approved:
        return text, scan
    shown = ", ".join(approved[:MAX_LABELS]) + (f", +{len(approved) - MAX_LABELS} more" if len(approved) > MAX_LABELS else "")
    note = f"approved at entry ({approval.label}, {approval.approves}): {len(approved)} item(s) not judged again: {shown}"
    dropped = len(scan.windows) - len(windows)  # carried extra windows are no longer needed (live 2026-10-20: "1 scanned, 15 needed")
    return rebuilt, scan.model_copy(update={"primary_sources": sources, "windows": windows,
                                            "windows_needed": max(1, scan.windows_needed - dropped),
                                            "partial": (*scan.partial, note),
                                            "approved_sources": tuple(approved), "approval": approval.label})
