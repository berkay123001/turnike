"""Read a posted Turnike receipt back from its MR note: the inverse of gate/receipt_design.py and
gate/approval_receipt.py, for scripts/hold_ledger.py.

Every ESCALATE a person then approves with `turnike-approve` is a label (a person judged that hold
unnecessary for that step), and every hold nobody approved and every BLOCK is information too. The
receipts on the merge requests already carry all of it, so the ledger reads them instead of asking for
new records. Pure functions over the note text: no API, no policy, no model.

    parse_receipt(body) -> Receipt | None      one note; None for anything without a receipt's shape
    skip_reason(body) -> str                   why parse_receipt said None (the ledger counts these)
    unique_receipts(receipts) -> (kept, dropped) a retried job posts the same receipt twice; keep the first
    link_approvals(receipts) -> receipts       exit hold <- approval <- verify, by the ids the notes name
    hold_keys(receipt) -> rule ids             what a hold or BLOCK is counted under

The text is untrusted: anyone who can comment can post a note with a receipt marker. So parsing never
raises, every pattern is bounded (a 1 MB hostile note costs linear time, and notes over MAX_BODY are not
read at all), and links only join receipts the same account posted.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field, replace
from typing import Iterable, Mapping, Sequence

from gate.explain import ESCALATE_DEFAULT_ID, RULE_CATALOG, THRESHOLD_ID
from gate.receipt_design import QUESTIONS, ZWSP

STAGES = ("entry", "exit", "approve", "verify")
GATE_OUTCOMES = ("ALLOW", "ESCALATE", "BLOCK")
APPROVE_OUTCOMES = ("APPROVED", "NOT APPROVED")
HOLD = "ESCALATE"
GATE_UNAVAILABLE = "gate_unavailable"
NO_RULE = "no_rule"
MAX_BODY = 64_000  # a posted receipt is 2-6 kB; anything far larger is not one of ours
# Headlines of the holds no rule made (gate/explain.py catalog; turnike-policy.yml `explanations:` repeats them).
NO_RULE_HEADLINES: Mapping[str, str] = {
    str(RULE_CATALOG[THRESHOLD_ID]["short"]): THRESHOLD_ID,
    str(RULE_CATALOG[ESCALATE_DEFAULT_ID]["short"]): ESCALATE_DEFAULT_ID,
}

_ID = r"[\w-]{1,64}"
_OPEN = re.compile(rf"^<!-- turnike:receipt v([0-9]{{1,3}}) · decision ({_ID}) -->")
_CLOSE = re.compile(r"<!-- turnike-receipt stage=(\w{1,20}) pipeline=([0-9]{1,19}|-) -->")
_DEFAULT_NOTE = re.compile(r"^## Turnike Receipt\b")  # gate/render_note.py, the fallback when the design fails
_BADGE = re.compile(r"\\textbf\{\\ ([A-Z\\ ]{1,40}?)\\ \}")
_FOOTER = re.compile(r"^(NOT APPROVED|APPROVED|ALLOW|ESCALATE|BLOCK) · ")
_TICKET_STAGE = re.compile(r"^TURNIKE · (?:(ENTRY|EXIT|VERIFY) GATE|APPROVAL)\b")
_SCORE = re.compile(r"^(▶ |  )(\w{1,40}) +[█░]{10} +([0-9]{1,3}(?:\.[0-9]{1,6})?) +(\S.*)$")
_RULE_ITEM = re.compile(r"^- `([\w.-]{1,100})")
_MORE_RULES = re.compile(r"^- \+([0-9]{1,6}) more rules? in the audit record")
_WHY_RULE = re.compile(r"^[0-9]{1,3} · rule ([\w.-]{1,100}) *$")
_APPROVES = re.compile(rf"^approves ({_ID}) · ")
_APPROVAL_RULES = re.compile(r"^rules {4}(\S.*)$")
_BY = re.compile(r"^by {7}@(\S{1,100}) · (\S.*)$")
_FOUND = re.compile(r"^found {4}(\S.*)$")
_FOR_HOLD = re.compile(r"\bfor ([A-Z]?[0-9]{1,12})\b")
_APPROVAL_LINE = re.compile(r"^\*\*Approval\*\* (approved|skipped|void)\b")
_APPROVED_BY = re.compile(r"approved by @(\S{1,100}) \(([^)]{0,80})\)")
_RECEIPT_FOR = re.compile(rf"receipt ({_ID}) for ({_ID})")
_HUMAN = re.compile(rf"^human {{2}}@(\S{{1,100}}) \(([^)]{{0,80}})\) · ({_ID}) · ")
_NONE_RULE = "no rule (threshold)"


@dataclass(frozen=True)
class Score:
    """One model question as the receipt's ticket shows it (coarse: two decimals)."""

    p: float
    label: str
    tripped: bool


@dataclass(frozen=True)
class Receipt:
    """One posted receipt. Content fields come from the note text; the caller fills where it was posted
    (`project` .. `posted_by`) and link_approvals fills the links (`approved_by` .. `verify_rules`)."""

    decision_id: str
    stage: str
    outcome: str
    pipeline: int | None = None
    headline: str = ""
    rules: tuple[str, ...] = ()
    rules_more: int = 0  # "+N more rules in the audit record": not on the receipt, not counted
    hold_reason: str | None = None  # a hold or BLOCK no rule made: allow_min, escalate_default, gate_unavailable
    scores: Mapping[str, Score] = field(default_factory=dict)
    approves: str | None = None  # approve: the exit receipt it approves; verify: the exit receipt it names
    approval_ref: str | None = None  # verify: the approval receipt it names
    approval_status: str | None = None  # verify: approved / skipped / void, as its Approval line says
    approver: str | None = None  # approve: who ran the job; verify: who approved
    approver_role: str | None = None
    refusal: str | None = None  # approve, NOT APPROVED: what the job found
    project: str = ""
    mr_iid: int = 0
    note_id: int = 0
    created_at: str = ""
    posted_by: str = ""
    approved_by: str | None = None  # exit hold: the person whose APPROVED receipt names it
    approval_id: str | None = None
    verify_id: str | None = None  # exit hold and approval: the last verify receipt naming that approval
    verify_outcome: str | None = None
    verify_rules: tuple[str, ...] = ()  # what that verify receipt held or stopped on (hold_keys)

    @property
    def is_hold(self) -> bool:
        return self.stage in ("entry", "exit", "verify") and self.outcome == HOLD


def _clean(text: str) -> str:
    """Undo the receipt's guards for reading: zero-width spaces out, HTML entities back."""
    return html.unescape(text.replace(ZWSP, "")).strip()


def _fences(lines: Sequence[str]) -> list[list[str]]:
    """The ```text blocks, in order (the ticket first, then "Why (evidence)" when there is one)."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in lines:  # local accumulators: a hostile note may have tens of thousands of lines
        if current is None and line.strip() == "```text":
            current = []
        elif current is not None and line.strip() == "```":
            blocks.append(current)
            current = None
        elif current is not None:
            current.append(line)
    return blocks


def _opening(body: str) -> tuple[str, str] | None:
    """(version, decision id) from the first line's marker."""
    match = _OPEN.match(body.lstrip())
    return (match.group(1), match.group(2)) if match else None


def _closing(body: str) -> tuple[str | None, int | None]:
    """(stage, pipeline) from the last line's marker; pipeline None when it is '-' or missing."""
    matches = _CLOSE.findall(body)
    if not matches:
        return None, None
    stage, pipeline = matches[-1]
    return stage, int(pipeline) if pipeline != "-" else None


def _outcome(lines: Sequence[str], ticket: Sequence[str]) -> str | None:
    """The badge word; else the ticket's last line ("ESCALATE · model · ms · credits")."""
    for line in lines[:3]:
        match = _BADGE.search(line)
        if match:
            return match.group(1).replace("\\ ", " ").strip()
    footer = next((m for m in (_FOOTER.match(x) for x in reversed(ticket)) if m), None)
    return footer.group(1) if footer else None


def _stage(marker_stage: str | None, ticket: Sequence[str], decision_id: str) -> str | None:
    """The closing marker's stage; else the ticket header; else the decision id's letter."""
    if marker_stage in STAGES:
        return marker_stage
    head = _TICKET_STAGE.match(ticket[0]) if ticket else None
    if head:
        return head.group(1).lower() if head.group(1) else "approve"
    return {"E": "entry", "X": "exit", "A": "approve", "V": "verify"}.get(decision_id[:1])


def _headline(lines: Sequence[str]) -> str:
    for line in lines[:3]:
        if "&nbsp;" in line:
            return _clean(line.split("&nbsp;", 1)[1].replace("**", ""))
    return ""


def _rules(lines: Sequence[str]) -> tuple[tuple[str, ...], int]:
    """Rule ids of "**Rules that fired**" (the receipt shows at most three) and the "+N more" count."""
    start = next((i for i, line in enumerate(lines) if line.startswith("**Rules that fired**")), None)
    if start is None or lines[start].removeprefix("**Rules that fired**").strip():
        return (), 0  # no section, or "**Rules that fired** none"
    ids: list[str] = []
    more = 0
    for line in lines[start + 1:]:
        if not line.startswith("- "):
            break
        item, extra = _RULE_ITEM.match(_clean(line)), _MORE_RULES.match(line)
        ids += [item.group(1)] if item else []
        more = int(extra.group(1)) if extra else more
    return tuple(ids), more


def _scores(ticket: Sequence[str]) -> dict[str, Score]:
    """The model questions that have a number on the ticket (gaps such as "checked at the exit gate" have none)."""
    matches = (m for m in (_SCORE.match(line) for line in ticket) if m and m.group(2) in QUESTIONS)
    return {m.group(2): Score(p=float(m.group(3)), label=_clean(m.group(4)).lower(), tripped=m.group(1) == "▶ ")
            for m in matches}


def _hold_reason(outcome: str, rules: tuple[str, ...], body: str, headline: str, why: Sequence[str]) -> str | None:
    """For a hold or BLOCK no rule made: failed closed, the threshold, the autonomy hold, or unknown."""
    if outcome not in (HOLD, "BLOCK") or rules:
        return None
    if "**Gate unavailable**" in body:
        return GATE_UNAVAILABLE
    named = next((m.group(1) for m in (_WHY_RULE.match(x.strip()) for x in why) if m
                  and m.group(1) in (THRESHOLD_ID, ESCALATE_DEFAULT_ID)), None)
    if named:
        return named
    short = headline.split(". ", 1)[1] if ". " in headline else headline
    return NO_RULE_HEADLINES.get(short.strip(), NO_RULE)


def _ticket_value(ticket: Sequence[str], pattern: re.Pattern[str]) -> re.Match[str] | None:
    return next((m for m in (pattern.match(_clean(line)) for line in ticket) if m), None)


def _approval_fields(ticket: Sequence[str], headline: str) -> dict[str, object]:
    """approve receipt: the exit receipt it approves, the rules that held it (all of them), who, refusal."""
    approves = _ticket_value(ticket, _APPROVES)
    named = _FOR_HOLD.search(headline)
    rules = _ticket_value(ticket, _APPROVAL_RULES)
    rule_ids = tuple(r.strip() for r in rules.group(1).split(",")) if rules else ()
    by = _ticket_value(ticket, _BY)
    found = _ticket_value(ticket, _FOUND)
    return {"approves": approves.group(1) if approves else (named.group(1) if named else None),
            "rules": () if rule_ids == (_NONE_RULE,) else tuple(r for r in rule_ids if r),
            "approver": by.group(1) if by else None, "approver_role": by.group(2).strip() if by else None,
            "refusal": found.group(1).strip() if found else None}


def _verify_fields(lines: Sequence[str], ticket: Sequence[str], headline: str) -> dict[str, object]:
    """verify receipt: the approval its Approval line (or ticket, or headline) names, and its status."""
    text = next((t for t in (_clean(x) for x in lines) if _APPROVAL_LINE.match(t)), "")
    status = _APPROVAL_LINE.match(text)
    by, ref = _APPROVED_BY.search(text), _RECEIPT_FOR.search(text)
    human = _ticket_value(ticket, _HUMAN)
    named = _FOR_HOLD.search(headline) if "approved for" in headline else None
    return {"approval_status": status.group(1) if status else ("approved" if human else None),
            "approval_ref": ref.group(1) if ref else (human.group(3) if human else None),
            "approves": ref.group(2) if ref else (named.group(1) if named else None),
            "approver": by.group(1) if by else (human.group(1) if human else None),
            "approver_role": by.group(2) if by else (human.group(2) if human else None)}


def skip_reason(body: str) -> str:
    """Why parse_receipt returns None for this note: "not a receipt" without any receipt marker, "" when it
    parses, else a short reason the ledger counts."""
    if not isinstance(body, str):
        return "not a receipt"
    opening = _opening(body)
    if opening is None:
        default = _DEFAULT_NOTE.match(body.lstrip()) and _CLOSE.search(body[-400:])
        return "default note (not read)" if default else "not a receipt"
    if len(body) > MAX_BODY:
        return "too long"
    version, decision_id = opening
    if version != "1":
        return f"receipt version v{version}"
    if decision_id.upper() == "SUMMARY":
        return "summary"
    lines = body.splitlines()
    fences = _fences(lines)
    stage = _stage(_closing(body)[0], fences[0] if fences else [], decision_id)
    if stage is None:
        return "no stage"
    outcome = _outcome(lines, fences[0] if fences else [])
    if outcome is None:
        return "no outcome"
    allowed = APPROVE_OUTCOMES if stage == "approve" else GATE_OUTCOMES
    return "" if outcome in allowed else f"outcome {outcome[:20]} at stage {stage}"


def parse_receipt(body: str) -> Receipt | None:
    """The receipt in one MR note, or None (see skip_reason) for any other shape. Never raises."""
    if skip_reason(body):
        return None
    _, decision_id = _opening(body) or ("", "")
    lines = body.splitlines()
    fences = _fences(lines)
    ticket, why = (fences[0] if fences else []), (fences[1] if len(fences) > 1 else [])
    marker_stage, pipeline = _closing(body)
    stage = str(_stage(marker_stage, ticket, decision_id))
    outcome = str(_outcome(lines, ticket))
    headline = _headline(lines)
    base = Receipt(decision_id=decision_id, stage=stage, outcome=outcome, pipeline=pipeline, headline=headline)
    if stage == "approve":
        return replace(base, **_approval_fields(ticket, headline))  # type: ignore[arg-type]
    rules, more = _rules(lines)
    extra = _verify_fields(lines, ticket, headline) if stage == "verify" else {}
    return replace(base, rules=rules, rules_more=more, scores=_scores(ticket),
                   hold_reason=_hold_reason(outcome, rules, body, headline, why), **extra)  # type: ignore[arg-type]


def hold_keys(receipt: Receipt) -> tuple[str, ...]:
    """What a hold or BLOCK counts under: every rule that fired, else its no-rule outcome."""
    return receipt.rules or ((receipt.hold_reason or NO_RULE),)


def _identity(r: Receipt) -> tuple[object, ...]:
    return (r.project, r.mr_iid, r.posted_by, r.stage, r.pipeline, r.decision_id, r.outcome)


def unique_receipts(receipts: Iterable[Receipt]) -> tuple[tuple[Receipt, ...], int]:
    """Drop repeated posts of the same receipt (a retried CI job posts it again); the first post wins."""
    ordered = sorted(receipts, key=lambda r: (r.created_at, r.note_id))
    seen: set[tuple[object, ...]] = set()
    kept: list[Receipt] = []
    for receipt in ordered:
        if _identity(receipt) not in seen:
            seen.add(_identity(receipt))
            kept.append(receipt)
    return tuple(kept), len(ordered) - len(kept)


def _latest(found: Sequence[Receipt]) -> Receipt | None:
    return max(found, key=lambda r: (r.created_at, r.note_id)) if found else None


def _held_by(approval: Receipt, group: Sequence[Receipt]) -> Receipt | None:
    """The hold an approval names: an exit hold, or (since 2026-10-19, turnike-approve-entry) an entry hold when
    the approved receipt id starts with E. Same pipeline first (the approve job runs in the hold's pipeline),
    else the same receipt id; the latest one posted before the approval."""
    stage = "entry" if str(approval.approves or "").startswith("E") else "exit"
    holds = [r for r in group if r.stage == stage and r.outcome == HOLD]
    same = [r for r in holds if approval.pipeline is not None and r.pipeline == approval.pipeline]
    named = same or [r for r in holds if r.decision_id == approval.approves]
    return _latest([r for r in named if r.created_at <= approval.created_at] or named)


def _verified_by(approval: Receipt, hold: Receipt | None, group: Sequence[Receipt]) -> Receipt | None:
    """The last verify receipt that names this approval (or, approved, its exit receipt)."""
    hold_id = hold.decision_id if hold is not None else approval.approves
    return _latest([r for r in group if r.stage == "verify" and (
        r.approval_ref == approval.decision_id or (r.approval_status == "approved" and r.approves == hold_id))])


def _completed_rules(hold: Receipt, approval: Receipt) -> tuple[tuple[str, ...], int]:
    """The approval ticket lists every rule; it replaces a hold's truncated list when it covers it."""
    if hold.rules_more and approval.rules and set(hold.rules) <= set(approval.rules):
        return approval.rules, 0
    return hold.rules, hold.rules_more


def _verify_link(verify: Receipt | None) -> dict[str, object]:
    if verify is None:
        return {"verify_id": None, "verify_outcome": None, "verify_rules": ()}
    held = verify.outcome in (HOLD, "BLOCK")
    return {"verify_id": verify.decision_id, "verify_outcome": verify.outcome,
            "verify_rules": hold_keys(verify) if held else ()}


def link_approvals(receipts: Sequence[Receipt]) -> tuple[Receipt, ...]:
    """Each APPROVED receipt marks the exit hold it names (approved_by, approval_id) and both carry the
    last verify receipt that names the approval. Links stay inside one merge request and join only receipts
    the same account posted (CI posts all of them with one token; a forged note from another account links
    to nothing). The first APPROVED receipt for a hold wins. Input order is kept; inputs are not changed."""
    groups: dict[tuple[str, int, str], list[Receipt]] = {}
    for r in receipts:
        groups.setdefault((r.project, r.mr_iid, r.posted_by), []).append(r)
    position = {id(r): i for i, r in enumerate(receipts)}
    linked = list(receipts)
    approvals = sorted((r for r in receipts if r.stage == "approve" and r.outcome == "APPROVED"),
                       key=lambda r: (r.created_at, r.note_id))
    for approval in approvals:
        group = groups[(approval.project, approval.mr_iid, approval.posted_by)]
        hold = _held_by(approval, group)
        verify = _verify_link(_verified_by(approval, hold, group))
        linked[position[id(approval)]] = replace(approval, **verify)  # type: ignore[arg-type]
        current = linked[position[id(hold)]] if hold is not None else None
        if current is None or current.approval_id is not None:
            continue
        rules, more = _completed_rules(current, approval)
        linked[position[id(hold)]] = replace(current, approved_by=approval.approver, approval_id=approval.decision_id,
                                             rules=rules, rules_more=more, **verify)  # type: ignore[arg-type]
    return tuple(linked)
