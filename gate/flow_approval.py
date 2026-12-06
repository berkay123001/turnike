"""The flow's exit and entry steps wait for a person to approve an ESCALATE (opt-in; docs/APPROVE_LOOP_SPEC.md).

Off unless the TARGET-branch policy sets `approve.flow_wait_s` > 0. Then, when the CI record is an
approvable ESCALATE, `gate.flow_gate exit` polls the exit pipeline's `turnike-approve` job (and, since
2026-10-19, `gate.flow_gate entry` polls the MR head pipeline's `turnike-approve-entry` job) for at most that
long, bounded by the step's own 600 s timeout, and re-checks any approval exactly as turnike-verify
does (gate/approval_check.py; the flow has no token of its own and the members API answers 401 or 403, so the access level
is not re-read here: the protected environment and the approve job check it, and the flow's verify step then
requires the CI turnike-verify record, which re-reads it with a token, gate/flow_verify.py). Only an
`approved` check turns the route into ALLOW; the record itself stays the ESCALATE the gate wrote, and the check
is kept in <stage>.approval.json, in the workspace and in the trusted state (gate/flow_state.py), for the summary
note; the note reads the trusted copy only (2026-10-20, external audit: the executor can rewrite the workspace one).
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Mapping

from gate.approval import not_approvable, proposal_digest
from gate.approval_check import check_approval
from gate.approval_schema import ApprovalCheck
from gate.approval_text import check_sentence
from gate.flow_state import write_state
from gate.gitlab_api import GitLabError, project_path, transient
from gate.plain_text import defuse_mentions
from gate.schema import DecisionRecord, PolicyFile
from gate.verify_collect import pipeline_for_sha

STAGES = ("entry", "exit")
EXIT_STEP_S = 570.0  # the gate steps' run_command timeout is 600 s; keep a margin for the route write


def approval_file(stage: str) -> str:
    """<stage>.approval.json: the re-checked approval the summary note reports."""
    return f"{stage}.approval.json"


Sleep = Callable[[float], None]
Clock = Callable[[], float]


def approvable(record: Mapping[str, Any]) -> bool:
    """An available exit ESCALATE with no BLOCK rule (spec invariant 1); anything unreadable is not."""
    try:
        return not_approvable(DecisionRecord.model_validate(dict(record))) is None
    except ValueError:
        return False


def approval_budget(policy: PolicyFile, elapsed_s: float) -> float:
    """Seconds the exit step may still wait: the policy's flow_wait_s, never past the step's timeout."""
    return max(0.0, min(float(policy.approve.flow_wait_s), EXIT_STEP_S - elapsed_s))


def wait_for_approval(api: Any, project: str, iid: int, sha: str, record: Mapping[str, Any],
                      proposal: Mapping[str, Any] | None, policy: PolicyFile, sleep: Sleep, budget_s: float,
                      poll_s: float, clock: Clock = time.monotonic, stage: str = "exit") -> ApprovalCheck | None:
    """Poll until the approval holds, the pipeline turns out to have no approve job, or the budget runs out
    (counted in sleep time and on the clock, so slow API calls cannot stretch it).

    `sha` is the commit whose pipeline holds the record: the proposal commit at exit, the MR head at entry
    (`proposal` is then None). Returns the last check (None when that pipeline cannot be found)."""
    deadline = clock() + budget_s
    pipeline = pipeline_for_sha(api, project, iid, sha)
    if pipeline is None:
        return None
    jobs_path = f"projects/{project_path(project)}/pipelines/{pipeline['id']}/jobs"
    plan_sha = proposal_digest(proposal) if stage == "exit" and proposal is not None else ""
    waited = 0.0
    while True:
        try:
            jobs = api.get_json(jobs_path, {"per_page": 100}) or []
        except GitLabError as exc:  # a transient failure costs one poll, not the approval
            if not transient(exc):
                raise
            jobs = None
        if jobs is None:
            out_of_time = waited + poll_s > budget_s or clock() + poll_s > deadline
            if out_of_time:
                return None
            sleep(poll_s)
            waited += poll_s
            continue
        check = check_approval(api, project, iid, int(pipeline["id"]), jobs, record, plan_sha,
                               sha if stage == "exit" else "", policy, require_level=False, stage=stage)
        out_of_time = waited + poll_s > budget_s or clock() + poll_s > deadline
        if check.status == "approved" or check.outcome == "skipped_no_job" or out_of_time:
            return check
        sleep(poll_s)
        waited += poll_s


def save(check: ApprovalCheck, workdir: Path, stage: str = "exit") -> None:
    """The workspace copy (receipts, people) and the trusted copy (the summary note's only source)."""
    write_state(approval_file(stage), check.model_dump_json(indent=2), workdir)


def summary_line(state_dir: Path, stage: str = "exit") -> str | None:
    """'- person approval of the exit ESCALATE: approved by @​user ...' for the flow's summary note.

    `state_dir` is the directory whose copy is believed: the flow passes the trusted state, never turnike-flow/."""
    path = state_dir / approval_file(stage)
    if not path.is_file():
        return None
    try:
        check = ApprovalCheck.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return defuse_mentions(f"- person approval of the {stage} ESCALATE: {check_sentence(check)}")


def summary_lines(state_dir: Path) -> list[str]:
    """One line per stage a person approved (or whose approval was checked), entry first."""
    return [line for line in (summary_line(state_dir, stage) for stage in STAGES) if line]
