"""Trusted re-check of a person's approval of an exit or entry ESCALATE (turnike-verify and the flow).

The approve job runs the MR branch's CI files, so its record is a claim. This module believes only
what the API says: the latest `turnike-approve` (exit) or `turnike-approve-entry` (entry) job of the held
record's pipeline succeeded, the person GitLab says ran it is the approver the record names, that job is a
successful deployment of the protected environment `approve.environment` by the Deployments API, that person is
no bot or flow account and holds `approve.min_access_level`; and the record binds to exactly the held record
(at exit also the gated plan and proposal commit) and the target policy in use (gate/approval.py
`binding_problem`). The approval time is the job's `finished_at` from the API, never the record's own timestamp.

The deployment check (2026-10-20, external audit): the MR author controls the MR's `.gitlab-ci.yml` and can
override the included approve job with one of the same name, no `environment:` key, a script that uploads a
record naming themselves, and let it run automatically. That job succeeds, its API `user` is the author, and with
a policy that allows Developers every earlier check held. A deployment of the protected environment is what a
Developer cannot produce (Settings > CI/CD > Protected environments, allowed to deploy: Maintainers), so an
approve job counts only when `GET projects/:id/deployments?environment=<name>&status=success` lists a deployment
whose `deployable` is that job (same id, status success, same environment name). No such deployment is
`void_environment`; a list that cannot be read (any HTTP error, also 401/403 for a reader without the right) is
`void_unreadable`. Neither ever approves, with or without a token. The record's own `environment` field is
written by the job and never trusted.

    check_approval(api, project, iid, pipeline_id, jobs, record, plan_sha256, proposal_commit, policy,
                   require_level=True, stage="exit") -> ApprovalCheck(status approved | skipped | void, ...)

`require_level=True` (turnike-verify, which holds a token): the members API must answer, else the approval is
void. `require_level=False` (the flow, whose sandbox has no token of its own): only an HTTP 401 (anonymous) or 403 (the
sandbox's flow account may not read other members; live run 4 on !12, 2026-10-18) from the members API leaves the
level unchecked (`access_level` None); 404 (not a member) or any other error still voids it.

`skipped`: nobody approved (no job, never run, failed or canceled). `void`: an approval exists but does not
hold. Neither ever counts as an approval; the plan then stays unapproved and `verify_plan_not_approved`
fires as before.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from gate.approval import (
    approval_name,
    approval_receipt_id,
    approve_job_name,
    approver_problem,
    binding_problem,
    held_receipt_id,
    not_approvable,
    parse_approval,
    policy_digest,
)
from gate.approval_schema import ApprovalCheck, ApprovalRecord, Approver
from gate.gitlab_api import GitLabError, project_path
from gate.schema import DecisionRecord, PolicyFile

FAILED = frozenset({"failed", "canceled"})
DEPLOYMENTS_PER_PAGE = 100  # newest first: a just-finished approve job is on the first page
ANONYMOUS = 401  # no token: the members API cannot be read
FORBIDDEN = 403  # a token without the right to read other members (the Duo sandbox's flow account answers this)
LEVEL_UNREADABLE = frozenset({ANONYMOUS, FORBIDDEN})


def _base(pipeline_id: int, stage: str = "exit") -> dict[str, Any]:
    return {"stage": stage, "receipt_id": str(approval_receipt_id(pipeline_id)),
            "approves": str(held_receipt_id(stage, pipeline_id))}


def _skipped(pipeline_id: int, outcome: str, reason: str, job_id: Any = None, stage: str = "exit") -> ApprovalCheck:
    return ApprovalCheck(status="skipped", outcome=outcome, reason=reason, job_id=job_id, **_base(pipeline_id, stage))


def _void(pipeline_id: int, outcome: str, reason: str, job_id: Any, approval: ApprovalRecord | None = None,
          level: int | None = None, stage: str = "exit") -> ApprovalCheck:
    who = approval.approver if approval is not None else Approver()
    return ApprovalCheck(status="void", outcome=outcome, reason=reason, job_id=job_id, approver=who.username,
                         approver_id=who.id, access_level=level, **_base(pipeline_id, stage))


def member_level(api: Any, project: str, user_id: int) -> tuple[int | None, int | None]:
    """(access level, HTTP status of the failure): (40, None) when read, (None, 401/404/...) when not."""
    try:
        member = api.get_json(f"projects/{project_path(project)}/members/all/{user_id}")
    except GitLabError as exc:
        return None, exc.status or 0
    level = member.get("access_level") if isinstance(member, Mapping) else None
    return (level, None) if isinstance(level, int) else (None, 0)


def _is_bot(api: Any, user: Mapping[str, Any], user_id: int) -> bool:
    """The jobs API user's `bot` flag, or the users API's when that one has it."""
    if user.get("bot"):
        return True
    try:
        profile = api.get_json(f"users/{user_id}")
    except GitLabError:
        return False
    return bool(isinstance(profile, Mapping) and profile.get("bot"))


def _job_status(job: Mapping[str, Any] | None, pipeline_id: int, stage: str = "exit") -> ApprovalCheck | None:
    """A skipped check unless the latest approve-job attempt succeeded."""
    approves, job_name = held_receipt_id(stage, pipeline_id), approve_job_name(stage)
    if job is None:
        return _skipped(pipeline_id, "skipped_no_job", f"pipeline {pipeline_id} has no {job_name} job", stage=stage)
    status = str(job.get("status") or "")
    if status in FAILED:
        return _skipped(pipeline_id, "skipped_job_failed", f"{job_name} job {job.get('id')} is {status}", job.get("id"),
                        stage)
    if status != "success":
        return _skipped(pipeline_id, "skipped_not_run", f"{job_name} for {approves} is {status or 'unknown'}",
                        job.get("id"), stage)
    return None


def _read(api: Any, project: str, iid: int, pipeline_id: int, job_id: Any,
          record: Mapping[str, Any] | None, stage: str = "exit") -> tuple[ApprovalRecord, DecisionRecord]:
    name = approval_name(iid, pipeline_id, stage)
    raw = api.get_bytes(f"projects/{project_path(project)}/jobs/{job_id}/artifacts/{name}")
    return parse_approval(raw), DecisionRecord.model_validate(dict(record or {}))


def _deployment_of(deployment: Mapping[str, Any], job_id: Any, environment: str) -> bool:
    """True when `deployment` is a successful deployment of `environment` whose deployable is job `job_id`.

    Every field is required: an external deployment (no deployable), another environment's deployment that an
    answer did not filter, or a deployment whose job did not succeed never matches."""
    env, job = deployment.get("environment"), deployment.get("deployable")
    if not isinstance(env, Mapping) or not isinstance(job, Mapping):
        return False
    return (job.get("id") == job_id and str(job.get("status") or "") == "success"
            and str(deployment.get("status") or "") == "success" and str(env.get("name") or "") == environment)


def _deployments(api: Any, project: str, environment: str) -> tuple[Mapping[str, Any], ...]:
    """The successful deployments of `environment`, newest first (GitLabError when the list cannot be read)."""
    params = {"environment": environment, "status": "success", "per_page": DEPLOYMENTS_PER_PAGE,
              "order_by": "id", "sort": "desc"}
    listed = api.get_json(f"projects/{project_path(project)}/deployments", params)
    return tuple(d for d in (listed if isinstance(listed, list) else ()) if isinstance(d, Mapping))


def _deployment_check(api: Any, project: str, pipeline_id: int, job_id: Any, approval: ApprovalRecord,
                      environment: str, stage: str, require_level: bool = True) -> ApprovalCheck | None:
    """A void check unless the Deployments API lists job `job_id` as a successful deployment of `environment`.

    `require_level=False` is the flow's lenient mode (the Duo sandbox's reader may be refused other members and,
    possibly, deployments: 401/403). As with the members API, a refused list is then accepted: the flow's wait only
    decides whether the executor runs on the MR branch; turnike-verify re-checks with the token and voids a forged
    approval before anything leaves that branch. Any other error, and every error with a token, is void."""
    try:
        deployments = _deployments(api, project, environment)
    except GitLabError as exc:
        if exc.status in LEVEL_UNREADABLE and not require_level:
            return None
        return _void(pipeline_id, "void_unreadable", f"the deployments of {environment} could not be listed "
                     f"(HTTP {exc.status or 'error'})", job_id, approval, stage=stage)
    if any(_deployment_of(d, job_id, environment) for d in deployments):
        return None
    return _void(pipeline_id, "void_environment",
                 f"job {job_id} is not a deployment of the protected environment {environment}", job_id, approval,
                 stage=stage)


def _level_problem(level: int | None, status: int | None, name: str, require_level: bool) -> str | None:
    """Why the members API answer does not do (None when the level was read or anonymity is accepted)."""
    if level is not None:
        return None
    if status == 404:
        return f"@{name} is not a member of the project"
    if status in LEVEL_UNREADABLE and not require_level:
        return None
    return f"the access level of @{name} could not be read (HTTP {status or 'error'})"


def check_approval(api: Any, project: str, iid: int, pipeline_id: int, jobs: Sequence[Mapping[str, Any]],
                   record: Mapping[str, Any] | None, plan_sha256: str, proposal_commit: str,
                   policy: PolicyFile, require_level: bool = True, stage: str = "exit") -> ApprovalCheck:
    """What the API says about an approval of the `stage` record of `pipeline_id` (see the module doc)."""
    job = next((j for j in jobs if j.get("name") == approve_job_name(stage)), None)
    not_run = _job_status(job, pipeline_id, stage)
    if not_run is not None or job is None:
        return not_run if not_run is not None else _skipped(pipeline_id, "skipped_no_job", "no job", stage=stage)
    job_id = job.get("id")
    try:
        approval, held_record = _read(api, project, iid, pipeline_id, job_id, record, stage)
    except (GitLabError, ValueError) as exc:
        return _void(pipeline_id, "void_unreadable", type(exc).__name__, job_id, stage=stage)
    held = not_approvable(held_record)
    problem = held[1] if held else binding_problem(
        approval, mr_iid=iid, pipeline=pipeline_id, record=held_record, proposal_sha256=plan_sha256,
        proposal_commit=proposal_commit, policy_sha256=policy_digest(policy), stage=stage)
    if problem:
        return _void(pipeline_id, "void_binding", problem, job_id, approval, stage=stage)
    user = job.get("user") if isinstance(job.get("user"), Mapping) else {}
    name, uid = str(user.get("username") or ""), user.get("id")
    if not isinstance(uid, int) or uid != approval.approver.id or name.lower() != approval.approver.username.lower():
        return _void(pipeline_id, "void_approver", f"GitLab says @{name or 'unknown'} ran the job, the record names "
                     f"@{approval.approver.username or 'nobody'}", job_id, approval, stage=stage)
    not_deployed = _deployment_check(api, project, pipeline_id, job_id, approval, policy.approve.environment, stage,
                                     require_level)
    if not_deployed is not None:
        return not_deployed
    level, status = member_level(api, project, uid)
    found = _level_problem(level, status, name, require_level)
    if found is None:
        person = Approver(username=name, id=uid, access_level=level, bot=_is_bot(api, user, uid))
        problem_pair = approver_problem(person, policy, require_level=False)
        found = problem_pair[1] if problem_pair else None
    if found:
        return _void(pipeline_id, "void_approver", found, job_id, approval, level, stage)
    return ApprovalCheck(status="approved", outcome="approved", job_id=job_id, approver=name, approver_id=uid,
                         access_level=level, approved_at=str(job.get("finished_at") or ""), **_base(pipeline_id, stage))
