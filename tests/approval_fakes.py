"""!10 replayed as an exit ESCALATE that a maintainer approved through turnike-approve (offline).

The real !10 exit record X2595 was an ALLOW. These helpers turn it into the ESCALATE a person has to
approve (`outside_diff_escalate`, nothing else changed: same input sha, same gated proposal) and add the
turnike-approve job of the exit pipeline with its approval artifact, as the approve job would write it.
"""
from __future__ import annotations

import json
from typing import Any

from gate import approval
from gate.approval_schema import ApprovalRecord, Approver
from gate.policy import load_policy
from gate.schema import DecisionRecord, PolicyFile
from tests import verify_fakes as vf
from tests.gitlab_fakes import FakeGitLab, deployment, deployments_path

_REPO_POLICY = load_policy(vf.ROOT / "turnike-policy.yml")
# The repo file carries approve.min_access_level 30 (showcase project); the fakes exercise the library default 40.
POLICY = _REPO_POLICY.model_copy(update={"approve": _REPO_POLICY.approve.model_copy(update={"min_access_level": 40})})
APPROVE_JOB = 17209400000
APPROVER = {"id": 101, "username": "berkay", "bot": False}
APPROVED_AT = "2026-10-15T16:41:05+00:00"
EXIT_NAME = f"exit-{vf.IID}-{vf.EXIT_PIPELINE}.json"
APPROVAL_PATH = f"{vf.P}/jobs/{APPROVE_JOB}/artifacts/{approval.approval_name(vf.IID, vf.EXIT_PIPELINE)}"
MEMBER_PATH = f"{vf.P}/members/all/{APPROVER['id']}"
DEPLOYMENTS_PATH = deployments_path(vf.PROJECT)


def escalate_record() -> dict[str, Any]:
    data = json.loads((vf.EXIT_DIR / EXIT_NAME).read_text(encoding="utf-8"))
    return {**data, "decision": "ESCALATE", "hard_rules_fired": ["outside_diff_escalate"],
            "reasons": ["Hard rule 'outside_diff_escalate' fired (ESCALATE)"]}


def gated_proposal() -> dict[str, Any]:
    return json.loads((vf.EXIT_DIR / "exit-proposal.json").read_text(encoding="utf-8"))


def approval_record(level: int = 40, policy: PolicyFile = POLICY, **record_changes: Any) -> ApprovalRecord:
    inp = approval.ApprovalInput(
        mr_iid=vf.IID, pipeline=vf.EXIT_PIPELINE, job_id=APPROVE_JOB, commit=vf.PROPOSAL_SHA,
        approver=Approver(username=APPROVER["username"], id=APPROVER["id"], access_level=level),
        record=DecisionRecord.model_validate({**escalate_record(), **record_changes}),
        record_name=f"decisions/{EXIT_NAME}", proposal=gated_proposal(), policy=policy, environment=policy.approve.environment)
    return approval.decide_approval(inp, APPROVED_AT)


def approve_job(status: str = "success", user: dict[str, Any] | None = None) -> dict[str, Any]:
    """The jobs-API entry of the approve job (latest attempt); `finished_at` is the approval time verify shows."""
    return {"id": APPROVE_JOB, "name": "turnike-approve", "stage": "gate", "status": status, "allow_failure": True,
            "finished_at": APPROVED_AT if status == "success" else None,
            "user": dict(APPROVER if user is None else user)}


def escalated_api(job: dict[str, Any] | None = None, record: ApprovalRecord | None = None,
                  level: int | None = 40, diff: list[dict[str, Any]] | None = None) -> FakeGitLab:
    """mr10_api with the exit record an ESCALATE and (unless job is None) a turnike-approve job that ran as a
    deployment of the protected environment (the Deployments API lists it with the job's status)."""
    api = vf.mr10_api(diff)
    artifacts = f"{vf.P}/jobs/{vf.EXIT_JOB}/artifacts"
    api.bytes_map[f"{artifacts}/decisions/{EXIT_NAME}"] = json.dumps(escalate_record())
    jobs = vf.load(f"jobs-{vf.EXIT_PIPELINE}.json")
    api.json_map[f"{vf.P}/pipelines/{vf.EXIT_PIPELINE}/jobs"] = [*jobs, *([job] if job is not None else [])]
    api.json_map[DEPLOYMENTS_PATH] = [deployment(job)] if job is not None else []
    api.bytes_map[APPROVAL_PATH] = (record or approval_record()).model_dump_json()
    api.json_map[MEMBER_PATH] = {"__error__": 401} if level is None else {"id": APPROVER["id"], "access_level": level}
    return api


def exit_dir(tmp_path: Any) -> Any:
    """The exit artifacts directory with the ESCALATE record (for --plan <dir> replays)."""
    target = tmp_path / "exit"
    target.mkdir()
    (target / EXIT_NAME).write_text(json.dumps(escalate_record()), encoding="utf-8")
    for name in ("exit-proposal.json", "exit.context.json"):
        (target / name).write_text((vf.EXIT_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")
    return target
