"""Receipt and console wording for stage-"verify" records (used by gate/export_design.py).

Pure functions over a DecisionRecord whose `verify` block is set. Entry/exit records never reach this
module, so their receipts and Pages exports stay byte-identical. A verify record whose plan came from an
exit ESCALATE carries `verify.approval` (gate/approval_check.py): its receipt then names the person's
approval, or says it was skipped or void (gate/approval_text.py). Records without it render as before.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from gate.approval_schema import ApprovalCheck
from gate.approval_text import check_sentence, check_short, verified_after_approval
from gate.plain_text import strip_controls
from gate.schema import DecisionRecord, RuleExplanation

VERIFY_NEXT = "Nothing now. The flow posts its summary."
VERIFIED = "Verified. The change matches the approved plan."
STOPPED = "Stopped after execution."
HELD = "Held for a person."
UNAVAILABLE = "Turnike could not check the executor's commit, so it failed closed."
NO_RULE = "The change does not match the approved plan."


def _one_line(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _approval(record: DecisionRecord) -> ApprovalCheck | None:
    return record.verify.approval if record.verify is not None else None


def _sha(record: DecisionRecord) -> str:
    return (record.verify.commit if record.verify else "")[:8] or "unknown"


def verify_title(record: DecisionRecord) -> str:
    touched = record.verify.touched if record.verify else ()
    files = f"{len(touched)} file{'s' if len(touched) != 1 else ''}"
    return _one_line(f"Verify commit {_sha(record)} · {files} against the approved plan", 90)


def verify_short(record: DecisionRecord, explained: tuple[RuleExplanation, ...]) -> str:
    """The first fired rule that set the decision (a BLOCK rule names a BLOCK), else the first rule."""
    if not record.gate_available:
        return UNAVAILABLE
    rules = [e for e in explained if e.kind != "threshold"]
    deciding = next((e for e in rules if e.decision == record.decision), rules[0] if rules else None)
    return strip_controls(deciding.headline) if deciding else NO_RULE


def verify_headline(record: DecisionRecord, short: str) -> str:
    if record.decision == "ALLOW":
        check = _approval(record)
        return verified_after_approval(check) if check is not None and check.status == "approved" else VERIFIED
    lead = STOPPED if record.decision == "BLOCK" else HELD
    return f"{lead} {short}"


def verify_detail(record: DecisionRecord) -> str:
    info = record.verify
    plan = len(info.plan_paths) if info else 0
    return _one_line(f"commit {_sha(record)} vs the approved plan ({plan} planned path{'s' if plan != 1 else ''})", 120)


def _found(record: DecisionRecord) -> str:
    if not record.gate_available or record.verify is None:
        return "inputs unavailable, failed closed"
    facts = record.verify.facts
    planned = set(record.verify.plan_paths)
    off = [p for p in record.verify.touched if p not in planned]
    if off:
        return f"{len(off)} path{'s' if len(off) != 1 else ''} outside the plan: {_one_line(', '.join(off), 40)}"
    if facts.control_weakening:
        return "an added line weakens a control"
    return "every changed path is in the plan"


def _tests(record: DecisionRecord) -> str:
    facts = record.verify.facts if record.verify else None
    if facts is None or not facts.outcome_available:
        return "pipeline not read"
    state = "red" if facts.test_job_failed else "green"
    still = " · the failing test still fails" if facts.tests_still_failing else ""
    new = " · new failures" if facts.new_test_failures else ""
    return f"test job {state}{still}{new}"


def verify_ticket_lines(record: DecisionRecord, action: Mapping[str, Any]) -> list[str]:
    info = record.verify
    touched = list(info.touched) if info else []
    target = touched[0] + (f" +{len(touched) - 1} more" if len(touched) > 1 else "") if touched else "no files"
    counts = f" · +{info.facts.added_lines} −{info.facts.removed_lines}" if info else ""
    plan = list(info.plan_paths) if info else []
    plan_line = (plan[0] + (f" (+{len(plan) - 1})" if len(plan) > 1 else "")) if plan else "no plan"
    lines = [f"commit {_sha(record)} → {_one_line(target, 36)}{counts}",
             f"plan   {_one_line(plan_line, 40)}",
             f"found  {_found(record)}",
             f"tests  {_tests(record)}"]
    check = _approval(record)
    return [*lines, f"human  {_one_line(check_short(check), 52)}"] if check is not None else lines


def verify_approval_note(record: DecisionRecord) -> str | None:
    """The receipt's "Approval" line for a plan that was an exit ESCALATE; None otherwise."""
    check = _approval(record)
    return check_sentence(check) if check is not None else None


def verify_audit(record: DecisionRecord, state: str, meta: Mapping[str, Any], policy_file: str) -> dict[str, Any]:
    revert = record.verify is not None and record.verify.on_block == "revert"
    approval = {
        "pending": f"waiting for {_one_line(meta.get('reviewer') or 'a reviewer', 40)}",
        "stopped": "nothing to approve, the CI job reverts the commit" if revert
        else "nothing to approve, the commit stays until a person reverts it",
        "not_needed": "not needed, the change stays",
    }[state]
    check = _approval(record)
    if check is not None:
        approval = check_sentence(check)
    decided = record.model if record.gate_available else "turnike policy (inputs unavailable)"
    return {"proposed_by": f"GitLab Duo executor · commit {_sha(record)}", "decided_by": decided,
            "approval": approval, "approval_state": state, "input_sha256": record.input_sha256,
            "policy_version": record.policy_version, "autonomy": record.autonomy,
            "gate_available": record.gate_available, "policy_file": policy_file, "source": meta.get("source")}
