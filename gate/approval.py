"""The approval of an exit or entry ESCALATE: decide, build, parse and bind it (pure, no I/O; docs/APPROVE_LOOP_SPEC.md).

The manual CI jobs `turnike-approve` (an exit hold) and `turnike-approve-entry` (an entry hold, since
2026-10-19) run gate/approve_cli.py, which gathers the inputs and calls `decide_approval`; trusted code
(gate/approval_check.py) parses what the job wrote and re-checks it with `binding_problem`, `not_approvable`
and `approver_problem`.

    decide_approval(ApprovalInput, now) -> ApprovalRecord        status approved | refused, outcome id
    binding_problem(approval, mr_iid=..., ...) -> str | None    None when it binds to exactly this record

An approval binds to one record: its receipt id, MR, pipeline, `input_sha256` and the target policy's
digest; an exit approval also to the gated proposal's sha256 and the proposal commit. Any difference voids
it (spec invariant 2). An entry approval is bound to the CI entry record of one pipeline: a new push makes a
new pipeline and a new record, so it never carries over.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

from gate.approval_schema import USERNAME, ApprovalRecord, ApprovedRef, Approver
from gate.gitlab_evidence import is_bot_user
from gate.schema import DecisionRecord, PolicyFile

USERNAME_RE = re.compile(USERNAME)
APPROVE_JOB = "turnike-approve"
APPROVE_JOBS = {"exit": APPROVE_JOB, "entry": "turnike-approve-entry"}
GATE_JOBS = {"exit": "turnike-exit", "entry": "turnike-entry"}
APPROVAL_LETTER = "A"
EXIT_LETTER = "X"
ENTRY_LETTER = "E"
HELD_LETTERS = {"exit": EXIT_LETTER, "entry": ENTRY_LETTER}
ROLES = {10: "Guest", 15: "Planner", 20: "Reporter", 30: "Developer", 40: "Maintainer", 50: "Owner"}
Problem = tuple[str, str]


@dataclass(frozen=True)
class ApprovalInput:
    """Everything the approve job read: the record and plan it approves, the policy and who ran the job."""

    mr_iid: int
    pipeline: int
    job_id: int | None
    commit: str
    approver: Approver
    record: DecisionRecord | None
    record_name: str
    proposal: Mapping[str, Any] | None
    policy: PolicyFile | None
    environment: str = ""
    problem: str = ""  # why an input could not be read (shown on the refusal receipt)
    stage: str = "exit"  # the held stage the job approves: "exit" (needs the proposal) or "entry"


def _receipt(letter: str, pipeline: int | str | None) -> str | None:
    if pipeline is None or not str(pipeline).isdigit():
        return None
    return f"{letter}{int(pipeline) % 10000:04d}"


def approval_receipt_id(pipeline: int | str | None) -> str | None:
    """A + the last four pipeline digits: the approval receipt for X + the same digits."""
    return _receipt(APPROVAL_LETTER, pipeline)


def exit_receipt_id(pipeline: int | str | None) -> str | None:
    return _receipt(EXIT_LETTER, pipeline)


def held_receipt_id(stage: str, pipeline: int | str | None) -> str | None:
    """The receipt the approval names: X + pipeline digits for an exit hold, E + the digits for an entry hold."""
    return _receipt(HELD_LETTERS.get(stage, EXIT_LETTER), pipeline)


def approval_name(mr_iid: int, pipeline: int, stage: str = "exit") -> str:
    """The approval record's artifact path; an entry approval carries its stage in the name."""
    return f"decisions/approve-{mr_iid}-{pipeline}.json" if stage == "exit" else \
        f"decisions/approve-{stage}-{mr_iid}-{pipeline}.json"


def approve_job_name(stage: str) -> str:
    return APPROVE_JOBS.get(stage, APPROVE_JOB)


def role_name(level: int | None) -> str:
    if level is None:
        return "access level not read"
    return f"{ROLES[level]} ({level})" if level in ROLES else f"access level {level}"


def policy_digest(policy: PolicyFile) -> str:
    """sha256 of the loaded policy as canonical JSON (the approve job and verify load the same target file)."""
    data = json.loads(policy.model_dump_json())
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()


def proposal_digest(proposal: Any) -> str:
    """The same digest gate/verify_plan.py gives the gated proposal (`ApprovedPlan.sha256`)."""
    return hashlib.sha256(json.dumps(proposal, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def not_approvable(record: DecisionRecord) -> Problem | None:
    """Spec invariant 1: only an available ESCALATE with no BLOCK-severity rule can be approved."""
    if not record.gate_available:
        return "gate_unavailable", "the gate failed closed on this record, and an outage is never approved"
    if record.decision == "BLOCK" or any(e.decision == "BLOCK" for e in record.explanations):
        return "block_is_final", f"the record is a {record.decision} with a BLOCK rule; a BLOCK is final"
    if record.decision != "ESCALATE":
        return "nothing_to_approve", f"the record is an {record.decision}; only an ESCALATE waits for a person"
    return None


def approver_problem(approver: Approver, policy: PolicyFile, require_level: bool = True) -> Problem | None:
    """Who may approve: a known person, no bot or flow account, at least `approve.min_access_level`.

    `require_level=False` (a reader without a token that may read project members) accepts an unknown level."""
    name = approver.username
    if not name or approver.id is None:
        return "approver_unknown", "GitLab did not name the person who ran the job"
    if approver.bot or is_bot_user({"username": name, "bot": None}):  # flag or name pattern: stricter is safer
        return "approver_bot", f"@{name} is a bot or service account"
    if name.lower() in {a.lower() for a in policy.flow_accounts}:
        return "approver_bot", f"@{name} is a flow service account"
    need = policy.approve.min_access_level
    if approver.access_level is None:
        return ("approver_level", f"the access level of @{name} could not be read") if require_level else None
    if approver.access_level < need:
        return "approver_level", f"@{name} has {role_name(approver.access_level)}; approvals need {role_name(need)}"
    return None


def _ref(inp: ApprovalInput) -> ApprovedRef | None:
    if inp.record is None or inp.policy is None or (inp.stage == "exit" and inp.proposal is None):
        return None
    rec = inp.record
    plan = {"proposal_sha256": proposal_digest(inp.proposal), "proposal_commit": inp.commit} if inp.stage == "exit" else {}
    return ApprovedRef(stage=inp.stage, receipt_id=str(held_receipt_id(inp.stage, inp.pipeline)),  # type: ignore[arg-type]
                       record=inp.record_name, decision=rec.decision,
                       rules=(*rec.hard_rules_fired, *rec.model_rules_fired), input_sha256=rec.input_sha256,
                       record_timestamp=rec.timestamp, policy_sha256=policy_digest(inp.policy), **plan)


def safe_login(login: str) -> str:
    """A GitLab username as the job environment gave it, or '' when it is not one (a forged variable)."""
    return login if USERNAME_RE.fullmatch(login or "") else ""


def _first_problem(inp: ApprovalInput) -> Problem | None:
    rec, policy, stage = inp.record, inp.policy, inp.stage
    if stage not in APPROVE_JOBS:
        return "inputs_missing", f"no approval exists for a {stage} record"
    needed = (("record", rec), ("policy", policy)) + ((("proposal", inp.proposal),) if stage == "exit" else ())
    missing = [name for name, value in needed if value is None]
    if missing:
        detail = f" ({inp.problem})" if inp.problem else ""
        return "inputs_missing", f"the job could not read the {stage} {', '.join(missing)}{detail}"
    assert rec is not None and policy is not None
    if rec.stage != stage or rec.mr_iid != inp.mr_iid:
        return "inputs_missing", f"the record is a {rec.stage} record of !{rec.mr_iid}, not the {stage} record of !{inp.mr_iid}"
    return not_approvable(rec) or approver_problem(inp.approver, policy)


def decide_approval(inp: ApprovalInput, now: str) -> ApprovalRecord:
    """Approved, or refused with the first problem (record, then approver); the refusal is a record too."""
    problem = _first_problem(inp)
    outcome, reason = problem if problem else ("approved", "")
    stage = inp.stage if inp.stage in APPROVE_JOBS else "exit"
    return ApprovalRecord(stage=stage, receipt_id=str(approval_receipt_id(inp.pipeline)),  # type: ignore[arg-type]
                          status="refused" if problem else "approved",
                          outcome=outcome, reason=reason, mr_iid=inp.mr_iid, pipeline=inp.pipeline, job_id=inp.job_id,
                          timestamp=now, approver=inp.approver, approves=_ref(inp), environment=inp.environment)


def parse_approval(data: bytes | str | Mapping[str, Any]) -> ApprovalRecord:
    """An approval record from the job artifact; ValueError for anything else."""
    raw = json.loads(data) if isinstance(data, (bytes, str)) else data
    if not isinstance(raw, Mapping):
        raise ValueError("an approval record is a JSON object")
    return ApprovalRecord.model_validate(dict(raw))


def _same_commit(left: str, right: str) -> bool:
    short = min(len(left), len(right))
    return short >= 7 and left[:short] == right[:short]


def binding_problem(approval: ApprovalRecord, *, mr_iid: int, pipeline: int, record: DecisionRecord,
                    proposal_sha256: str = "", proposal_commit: str = "", policy_sha256: str,
                    stage: str = "exit") -> str | None:
    """None when `approval` approves exactly this record (and, at exit, plan and commit) and policy; else why not."""
    ref = approval.approves
    if approval.status != "approved" or ref is None:
        return f"the approve job refused ({approval.outcome}: {approval.reason})"
    held = held_receipt_id(stage, pipeline)
    checks = [
        (approval.stage == stage == ref.stage and record.stage == stage,
         f"it is a {ref.stage} approval; this is the {stage} record"),
        (approval.mr_iid == mr_iid and approval.pipeline == pipeline, f"it is for !{approval.mr_iid} pipeline {approval.pipeline}"),
        (approval.receipt_id == approval_receipt_id(pipeline) and ref.receipt_id == held,
         f"it names {ref.receipt_id}, not {held}"),
        (ref.decision == record.decision == "ESCALATE", f"it approved a {ref.decision}; the record is a {record.decision}"),
        (ref.input_sha256 == record.input_sha256, "it was for an older input (input_sha256 differs)"),
    ]
    if stage == "exit":
        checks += [
            (ref.proposal_sha256 == proposal_sha256, "it was for another plan (proposal sha256 differs)"),
            (_same_commit(ref.proposal_commit, proposal_commit), f"it was for commit {ref.proposal_commit[:8]}"),
        ]
    checks.append((ref.policy_sha256 == policy_sha256, "the target policy changed since the approval"))
    return next((why for ok, why in checks if not ok), None)
