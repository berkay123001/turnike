"""The flow's verify step (`gate.flow_gate verify`), run from the TRUSTED gate copy after the executor.

The CI `turnike-verify` job runs the MR branch's own `.gitlab-ci.yml`, `ci/turnike-gate.sh` and
`requirements-gate.txt`, and the executor's commit is exactly what could change them. So the flow does
not route on the CI record alone. It recomputes the verdict with the trusted code and the target-branch
policy, reading the commit, the gated plan and the pipeline through the API (anonymous reads, as the
other flow steps do). Then it takes the stricter of its own verdict and the CI record (when the job
exists).

* The proposal commit the exit gate published is remembered outside the workspace (`remember_proposal`,
  gate/flow_state.py), so a forged `turnike: proposal for the exit gate` commit cannot cut the executor's chain
  short or fake "no executor commit". The head equal to that sha means the executor made no commit: SKIP.
* The routed word and its reasons (`verify.decision.json`) go to the trusted state too; the summary note reads
  that copy, never the workspace one the executor could have written (2026-10-20, external audit).
* The verdict is about one commit: the head H captured before the pipeline wait. After the verdict the MR and
  its source branch are re-read; when either no longer ends at H, a commit pushed meanwhile was never judged,
  so the step holds (`branch_moved`, `held_after_move`: the gate outcome `verify_branch_moved`, ESCALATE; a
  BLOCK stays BLOCK). The CI job (gate/verify_cli.py) applies the same hold to its record (2026-10-20,
  external audit).
* A target policy without `verify.rules` means the stage is not configured: SKIP, the 1.8.0 behaviour.
* Anything that cannot be read or checked: ESCALATE.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import quote

from gate.builtin_rules import BRANCH_MOVED
from gate.explain import explain_rule
from gate.flow_state import drop_state, trusted_root, trusted_state, write_state
from gate.gitlab_api import GitLabError, project_path
from gate.policy import SEVERITY_ORDER
from gate.schema import DecisionRecord, PolicyFile
from gate.verify import ALL_PASSED, VerifyInput, unavailable_record, verify_decision
from gate.verify_collect import change_set, collect_bundle, outcome_of, pipeline_for_sha
from gate.verify_plan import PlanError

SKIP = "SKIP"
FAIL_CLOSED = "ESCALATE"
DECISIONS = ("ALLOW", "ESCALATE", "BLOCK")
PIPELINE_DONE = ("success", "failed", "canceled", "skipped", "manual")
PROPOSAL_SHA_FILE = "proposal.sha"
CiLookup = Callable[[Any, str, int, str, str], tuple[str, Any, Any]]
Sleep = Callable[[float], None]


def remember_proposal(sha: str, workdir: Path) -> None:
    """Keep the published proposal sha in the trusted state (outside the executor's file tools) and,
    as a fallback when that is not writable, in the workspace."""
    (workdir / PROPOSAL_SHA_FILE).write_text(sha, encoding="utf-8")
    if not (trusted_root() / "venv").is_dir():  # not the flow's trusted install (tests, local runs)
        return
    try:
        state = trusted_state()
        state.mkdir(parents=True, exist_ok=True)
        (state / PROPOSAL_SHA_FILE).write_text(sha, encoding="utf-8")
    except OSError:
        pass


def trusted_proposal(workdir: Path) -> str:
    """The sha the exit gate published: the trusted copy first, else the workspace fallback ('' if none)."""
    for path in (trusted_state() / PROPOSAL_SHA_FILE, workdir / PROPOSAL_SHA_FILE):
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    return ""


def wait_pipeline(api: Any, project: str, iid: int, sha: str, sleep: Sleep, wait_s: float,
                  poll_s: float) -> dict[str, Any] | None:
    """The MR pipeline of `sha` once it has finished (or the last one seen when the wait runs out)."""
    waited, pipeline = 0.0, None
    while waited < wait_s:
        pipeline = pipeline_for_sha(api, project, iid, sha)
        if pipeline is not None and pipeline.get("status") in PIPELINE_DONE:
            return pipeline
        sleep(poll_s)
        waited += poll_s
    return pipeline


def ci_word(lookup: CiLookup, api: Any, project: str, iid: int, sha: str) -> str | None:
    """The CI turnike-verify decision for `sha`; None when the pipeline has no such job (older CI config)."""
    state, record, job_id = lookup(api, project, iid, sha, "verify")
    if state == "gone" and job_id is None:
        return None
    if state != "done" or not isinstance(record, Mapping):
        return FAIL_CLOSED
    info = record.get("verify") or {}
    if record.get("stage") != "verify" or int(record.get("mr_iid", -1)) != iid or info.get("commit") != sha:
        return FAIL_CLOSED
    word = str(record.get("decision")) if record.get("gate_available", True) else FAIL_CLOSED
    return word if word in DECISIONS else FAIL_CLOSED


def local_record(api: Any, project: str, iid: int, sha: str, branch: str, pipeline: Mapping[str, Any] | None,
                 proposal: str, policy: PolicyFile) -> Any:
    """The verdict of the trusted code; any input it cannot read fails closed (gate_available false)."""
    try:
        bundle, plan = collect_bundle(api, project, iid, sha, branch, int(pipeline["id"]) if pipeline else None,
                                      None, expected_proposal=proposal, policy=policy, require_level=False)
    except (PlanError, GitLabError, KeyError, ValueError) as exc:
        return unavailable_record(iid, f"{type(exc).__name__}: {str(exc)[:160]}", policy, commit=sha)
    inp = VerifyInput(mr_iid=iid, commit=sha, plan=plan, changes=change_set(bundle), outcome=outcome_of(bundle))
    return verify_decision(inp, policy)


def unchecked_approval(record: Any) -> bool:
    """The plan was an exit ESCALATE approved by a person whose role this anonymous reader could not re-read.

    The flow then needs the CI turnike-verify record (it holds a token and re-reads the role) to agree."""
    check = record.verify.approval if getattr(record, "verify", None) is not None else None
    return check is not None and check.status == "approved" and check.access_level is None


def strictest(*words: str) -> str:
    return max(words, key=lambda w: SEVERITY_ORDER.get(w, SEVERITY_ORDER[FAIL_CLOSED]))  # type: ignore[arg-type]


# ----------------------------------------------------------------------------- the head after the verdict

def _short_error(exc: BaseException) -> str:
    """The failure without the request path ("HTTP 500", "transport error ReadTimeout")."""
    return str(exc).rsplit(": ", 1)[-1][:80] or type(exc).__name__


def _heads(api: Any, proj: str, iid: int) -> tuple[str, str]:
    """(the MR's head sha, the head sha of its source branch), both read now."""
    mr = api.get_json(f"projects/{proj}/merge_requests/{iid}")
    branch = str(mr.get("source_branch") or "")
    if not branch:
        raise GitLabError(f"GET projects/{proj}/merge_requests/{iid}: no source_branch")
    ref = api.get_json(f"projects/{proj}/repository/branches/{quote(branch, safe='')}")
    return str(mr.get("sha") or ""), str((ref.get("commit") or {}).get("id") or "")


def branch_moved(api: Any, project: str, iid: int, judged: str) -> str | None:
    """Gate-written reason when `judged` is no longer both the MR head and the source branch head, re-read after
    the verdict (a commit pushed meanwhile was never judged), or when that cannot be re-read; None while it still
    is. Only shas appear in the text (it reaches MR notes)."""
    try:
        mr_sha, head = _heads(api, project_path(project), iid)
    except (GitLabError, AttributeError, TypeError, ValueError) as exc:
        return (f"the MR head could not be re-read after the verdict ({_short_error(exc)}); whether the verified "
                f"commit {judged[:8]} is still the head is unknown")
    moved = next((sha for sha in (head, mr_sha) if sha != judged), None)
    if moved is None:
        return None
    return (f"the MR branch moved to {moved[:8] or 'an unknown commit'} after the verified commit {judged[:8]}; "
            "that commit was not judged")


def held_after_move(record: DecisionRecord, reason: str | None, policy: PolicyFile) -> DecisionRecord:
    """The record held because the branch moved after its verdict: the gate outcome `verify_branch_moved` (never a
    policy rule, gate/builtin_rules.py RESERVED_IDS) joins the fired rules with `reason` and its catalog text, and
    the decision rises to ESCALATE (a BLOCK stays BLOCK). Unchanged without a reason or when the record already
    failed closed. The input hash stays: what was judged did not change, the branch did."""
    if reason is None or not record.gate_available:
        return record
    explanation = explain_rule(BRANCH_MOVED, "verify", policy).model_copy(update={"decision": FAIL_CLOSED})
    kept = tuple(r for r in record.reasons if not r.startswith(ALL_PASSED))
    return record.model_copy(update={
        "decision": strictest(record.decision, FAIL_CLOSED),
        "hard_rules_fired": (*record.hard_rules_fired, BRANCH_MOVED),
        "reasons": (*kept, f"Gate rule '{BRANCH_MOVED}' fired (ESCALATE): {reason}"),
        "explanations": (*record.explanations, explanation),
    })


def verify_head(api: Any, project: str, iid: int, mr: Mapping[str, Any], head: str, policy: PolicyFile,
                lookup: CiLookup, sleep: Sleep, workdir: Path, wait_s: float, poll_s: float) -> str:
    """Route word for the MR source branch head `head` after the executor ran."""
    drop_state("verify.decision.json", workdir)
    if not policy.verify.rules:
        return SKIP
    proposal = trusted_proposal(workdir)
    if not proposal:
        return FAIL_CLOSED  # no exit-gate publication on record (e.g. live mode): nothing to compare with
    if head == proposal:
        return SKIP
    started = time.perf_counter()
    pipeline = wait_pipeline(api, project, iid, head, sleep, wait_s, poll_s)
    ci = ci_word(lookup, api, project, iid, head)
    record = local_record(api, project, iid, head, str(mr.get("source_branch") or ""), pipeline, proposal, policy)
    record = held_after_move(record, branch_moved(api, project, iid, head), policy)  # after the verdict, never before
    local = record.decision if record.gate_available else FAIL_CLOSED
    unchecked = unchecked_approval(record) and ci is None  # nobody with a token re-read the approver's role
    word = strictest(local, *([ci] if ci else []), *([FAIL_CLOSED] if unchecked else []))
    (workdir / "verify.local.json").write_text(record.model_dump_json(indent=2), encoding="utf-8")
    ci_note = f"CI turnike-verify {ci}" if ci else "no CI turnike-verify job"
    ci_note += "; approver role not re-checked without it" if unchecked else ""
    summary = {"decision": word, "reasons": [*record.reasons[:3], f"trusted recompute {local}; {ci_note}"],
               "model": record.model, "latency_ms": round((time.perf_counter() - started) * 1000.0)}
    write_state("verify.decision.json", json.dumps(summary, indent=2), workdir)
    return word
