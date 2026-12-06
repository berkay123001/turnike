"""Collect the verify stage's input from GitLab (CI) into a replayable JSON bundle.

Read-only API calls; a new module so the entry/exit collector (gate/gitlab_context.py) is untouched.

    bundle = collect_bundle(api, project, mr_iid, sha, source_branch, pipeline_id, job_id)
    plan = collect_plan(api, project, mr_iid, bundle["proposal_commit"])
    inp = input_from_bundle(bundle, plan)

Bundle (also what `python -m gate verify --bundle` reads offline):

    {"mr_iid", "commit", "source_branch", "proposal_commit",
     "commits": [{"id", "title", "author_name", "author_email", "committer_email"}],
     "diffs": [GitLab diff entries], "diff_truncated": bool, "branches": [names] | null,
     "outcome": Outcome | null}

plus `"branches_error": why` only when the commit's branch refs could not be read (the outcome likewise carries
`findings_error` only when the scanner counts could not be read) and `"diff_truncated_reason": why` only with
`diff_truncated` (the compare timed out, or the diff list is as long as the API reader's page cap and may have
been cut there: `gate.gitlab_api.list_may_be_cut`, external audit 2026-10-20): a read failure holds the commit,
it is never taken for a clean answer.

The outcome is the pipeline whose `sha` is the verified commit, nothing else: a green pipeline of another
commit, or a merged-results pipeline (its sha is the merge ref), validated other content (external audit,
2026-10-20). A pipeline id for another sha makes the outcome unavailable, which holds the commit.

The executor's commits are the first-parent chain from `sha` back to the flow's proposal commit
(`turnike: proposal for the exit gate`, at most MAX_CHAIN commits, no merge commits; the flow passes the sha
it published so a forged proposal-titled commit cannot cut the chain short); several executor commits are
judged together through the compare from the proposal commit to `sha`. The approved plan is the
`turnike-exit` job's gated proposal on the proposal commit's pipeline, never the branch copy.
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from gate.approval_check import check_approval
from gate.approval_schema import ApprovalCheck
from gate.gitlab_api import LIST_CAP, GitLabError, list_may_be_cut, project_path
from gate.gitlab_security import collect_security
from gate.verify_checks import COMPARE_TIMEOUT, ChangeSet, CommitInfo
from gate.verify_diff import parse_diffs
from gate.verify_outcome import Outcome, results_from_report
from gate.schema import PolicyFile
from gate.verify_plan import ApprovedPlan, PlanError, plan_from_artifacts

PROPOSAL_COMMIT = "turnike: proposal for the exit gate"
PROPOSAL_FILE = "turnike-flow/proposal.json"
EXIT_JOB = "turnike-exit"
GATE_JOBS = frozenset({"turnike-entry", "turnike-exit", "turnike-verify", "turnike-approve", "turnike-approve-entry"})
MAX_CHAIN = 5
OK_STATUSES = frozenset({"success", "skipped", "manual"})
LIST_CUT = f"diff list cut at the API page cap ({LIST_CAP} entries)"


def _commit_info(raw: Mapping[str, Any]) -> dict[str, str]:
    return {k: str(raw.get(k) or "") for k in ("id", "title", "author_name", "author_email", "committer_email")}


def _chain_end(commit: Mapping[str, Any], expected: str | None) -> bool:
    """Is `commit` the proposal commit the chain stops at? With the flow's trusted sha, only that one is;
    any other commit carrying the proposal title on the way is a forgery and fails the chain."""
    is_title = str(commit.get("title") or "") == PROPOSAL_COMMIT
    if expected is None:
        return is_title
    if str(commit.get("id")) == expected:
        return True
    if is_title:
        raise PlanError(f"{str(commit.get('id'))[:8]} carries the proposal title but is not the gated proposal commit")
    return False


def executor_chain(api: Any, project: str, sha: str,
                   expected_proposal: str | None = None) -> tuple[list[dict[str, Any]], str]:
    """(executor commits oldest first, proposal commit sha); PlanError when no proposal commit is near, the
    chain holds a merge commit, or (with `expected_proposal`) it reaches another proposal-titled commit first."""
    proj = project_path(project)
    chain: list[dict[str, Any]] = []
    current = sha
    for _ in range(MAX_CHAIN + 1):
        commit = api.get_json(f"projects/{proj}/repository/commits/{current}")
        if _chain_end(commit, expected_proposal):
            if not chain:
                raise PlanError(f"{sha[:8]} is the proposal commit itself: the executor made no commit")
            return list(reversed(chain)), str(commit["id"])
        parents = commit.get("parent_ids") or []
        if len(parents) > 1:
            raise PlanError(f"merge commit {str(commit.get('id'))[:8]} in the executor's commits")
        chain = [*chain, commit]
        if not parents:
            break
        current = str(parents[0])
    raise PlanError(f"no '{PROPOSAL_COMMIT}' commit within {MAX_CHAIN} parents of {sha[:8]}")


def _diffs(api: Any, project: str, commits: Sequence[Mapping[str, Any]], base: str,
           sha: str) -> tuple[list[Any], str | None]:
    """(diff entries, why they may be incomplete or None): one commit's own diff, or the compare of the whole
    executor range. `get_json` follows at most MAX_PAGES pages without saying so, so a list as long as that cap
    may have been cut; the compare's own answer gets the same length test (external audit, 2026-10-20)."""
    proj = project_path(project)
    if len(commits) == 1:
        diffs = list(api.get_json(f"projects/{proj}/repository/commits/{sha}/diff", {"per_page": 100}) or [])
        return diffs, LIST_CUT if list_may_be_cut(diffs) else None
    compare = api.get_json(f"projects/{proj}/repository/compare", {"from": base, "to": sha, "straight": "true"})
    diffs = list(compare.get("diffs") or [])
    if compare.get("compare_timeout"):
        return diffs, COMPARE_TIMEOUT
    return diffs, LIST_CUT if list_may_be_cut(diffs) else None


def _read_error(exc: GitLabError) -> str:
    """The failure without the request path ("HTTP 500", "transport error ReadTimeout")."""
    return str(exc).rsplit(": ", 1)[-1][:80]


def _branches(api: Any, project: str, sha: str) -> tuple[list[str] | None, str | None]:
    """(names of the branches holding `sha`, None), or (None, why the refs could not be read)."""
    try:
        refs = api.get_json(f"projects/{project_path(project)}/repository/commits/{sha}/refs", {"type": "branch"})
    except GitLabError as exc:
        return None, _read_error(exc)
    return [str(r.get("name")) for r in refs or [] if r.get("name")], None


def pipeline_for_sha(api: Any, project: str, iid: int, sha: str) -> dict[str, Any] | None:
    pipelines = api.get_json(f"projects/{project_path(project)}/merge_requests/{iid}/pipelines")
    matching = [p for p in pipelines or [] if p.get("sha") == sha]
    return max(matching, key=lambda p: p.get("id", 0)) if matching else None


def _test_report(api: Any, project: str, pipeline_id: int) -> tuple[dict[str, str] | None, str | None]:
    """(JUnit results of the pipeline, None), or (None, why they could not be read). GitLab answers 200 with
    total_count 0 for a pipeline without a JUnit report (all 34 field recordings), so an error is a read failure."""
    try:
        return results_from_report(api.get_json(f"projects/{project_path(project)}/pipelines/{pipeline_id}/test_report")), None
    except GitLabError as exc:
        return None, _read_error(exc)


def collect_plan(api: Any, project: str, iid: int, proposal_sha: str, policy: PolicyFile | None = None,
                 require_level: bool = True) -> tuple[ApprovedPlan, dict[str, str] | None]:
    """(plan from the turnike-exit job of the proposal commit's pipeline, that pipeline's JUnit results).

    With the target `policy`, an exit ESCALATE also gets the trusted re-check of a person's approval through
    the `turnike-approve` job of the same pipeline (gate/approval_check.py; `require_level=False` only for an
    anonymous reader, the flow)."""
    proj = project_path(project)
    pipeline = pipeline_for_sha(api, project, iid, proposal_sha)
    if pipeline is None:
        raise PlanError(f"no MR pipeline for the proposal commit {proposal_sha[:8]}")
    jobs = api.get_json(f"projects/{proj}/pipelines/{pipeline['id']}/jobs", {"per_page": 100})
    job = next((j for j in jobs or [] if j.get("name") == EXIT_JOB and j.get("status") in ("success", "failed")), None)
    if job is None:
        raise PlanError(f"no finished {EXIT_JOB} job in pipeline {pipeline['id']}")
    base = f"projects/{proj}/jobs/{job['id']}/artifacts"
    record = json.loads(api.get_bytes(f"{base}/decisions/exit-{iid}-{pipeline['id']}.json"))
    gated = json.loads(api.get_bytes(f"{base}/turnike/exit-proposal.json"))
    try:
        context = json.loads(api.get_bytes(f"{base}/turnike/exit.context.json"))
    except (GitLabError, ValueError):
        context = None
    committed = json.loads(api.get_bytes(
        f"projects/{proj}/repository/files/{quote(PROPOSAL_FILE, safe='')}/raw?ref={proposal_sha}"))
    plan = plan_from_artifacts(gated, record, context, f"{EXIT_JOB} job {job['id']}")
    if committed != gated:  # the exit job must have gated exactly the proposal the flow committed
        plan = plan.model_copy(update={"approved": False, "exit_decision": "gated a different proposal"})
    if policy is not None and plan.exit_decision == "ESCALATE":
        check = check_approval(api, project, iid, int(pipeline["id"]), jobs or [], record, plan.sha256, proposal_sha,
                               policy, require_level)
        plan = plan.model_copy(update={"approval": check})
    return plan, _test_report(api, project, int(pipeline["id"]))[0]


def _jobs_outcome(jobs: Sequence[Mapping[str, Any]], skip_job: int | None) -> tuple[dict[str, str], str]:
    """{name: status} of the pipeline's non-gate jobs and the derived pipeline status."""
    own = [j for j in jobs if j.get("id") != skip_job and j.get("name") not in GATE_JOBS
           and j.get("stage") not in ("gate", "deploy")]
    statuses = {str(j.get("name")): str(j.get("status")) for j in own}
    # A canceled job is not a passed one: it is folded into "failed" like a red job (audit follow-up 2026-10-20).
    failed = any(j.get("status") in ("failed", "canceled") and not j.get("allow_failure") for j in own)
    running = any(j.get("status") not in (*OK_STATUSES, "failed", "canceled") for j in own)
    return statuses, "failed" if failed else ("running" if running else "passed")


def other_commit(pipeline: Mapping[str, Any] | None, pipeline_id: int, commit: str) -> str | None:
    """Why `pipeline` is not the pipeline of `commit` (None when it is): its `sha` must equal the full commit
    sha. A green pipeline of another commit, or a merged-results pipeline whose sha is the merge ref, validated
    other content (external audit, 2026-10-20); a pipeline without a sha cannot be tied to the commit at all."""
    sha = str((pipeline or {}).get("sha") or "")
    if commit and sha == commit:
        return None
    return f"pipeline {pipeline_id} is for commit {sha[:8] or 'unknown'}, not {commit[:8]}"


def collect_outcome(api: Any, project: str, commit: str, pipeline_id: int | None, skip_job: int | None,
                    before_tests: dict[str, str] | None) -> Outcome:
    """The pipeline of the executor commit `commit`: job statuses, JUnit results and scanner counts. A pipeline
    of another sha is unavailable, never read as this commit's outcome."""
    if not pipeline_id:
        return Outcome(available=False, source="no pipeline id")
    proj = project_path(project)
    try:
        pipeline = api.get_json(f"projects/{proj}/pipelines/{pipeline_id}")
        mismatch = other_commit(pipeline, pipeline_id, commit)
        if mismatch is not None:
            return Outcome(available=False, source=mismatch)
        jobs = api.get_json(f"projects/{proj}/pipelines/{pipeline_id}/jobs", {"per_page": 100}) or []
    except GitLabError as exc:
        return Outcome(available=False, source=f"pipeline {pipeline_id}: {str(exc)[:80]}")
    statuses, status = _jobs_outcome(jobs, skip_job)
    findings, findings_error = _findings_now(api, project, pipeline, jobs)
    tests, tests_error = _test_report(api, project, int(pipeline_id))
    return Outcome(available=True, source=f"#{pipeline_id}", pipeline=status, jobs=statuses,
                   tests=tests, tests_error=tests_error, before_tests=before_tests,
                   findings=findings, findings_error=findings_error)


def _findings_now(api: Any, project: str, pipeline: Mapping[str, Any],
                  jobs: Sequence[Any]) -> tuple[dict[str, int] | None, str | None]:
    """(scanner counts of the pipeline through the API, None), or (None, why they could not be read)."""
    try:
        full_path = (api.get_json(f"projects/{project_path(project)}") or {}).get("path_with_namespace")
        security = collect_security(api, project, pipeline, jobs, full_path, None)
    except GitLabError as exc:
        return None, _read_error(exc)
    unread = tuple(security.get("security_unreadable", ((), None))[0] or ())
    if unread:  # a job produced the report but nothing could read it: the counts are unknown, not zero
        return None, "unreadable: " + ", ".join(unread)
    sast = security["sast"][0]
    return {"sast": sum(int(sast.get(k) or 0) for k in ("critical", "high", "medium")),
            "secrets": int(security["secrets"][0]), "dependency_high": int(security["dependency_high"][0])}, None


def collect_bundle(api: Any, project: str, iid: int, sha: str, source_branch: str,
                   pipeline_id: int | None = None, job_id: int | None = None,
                   expected_proposal: str | None = None, policy: PolicyFile | None = None,
                   require_level: bool = True) -> tuple[dict[str, Any], ApprovedPlan]:
    """(bundle, approved plan) for the executor commit `sha` of MR `iid`.

    Scanner reports are read through the API only, never from the checkout (the commit under judgement
    could ship its own gl-*-report.json). With `policy`, an exit ESCALATE's approval check is collected too
    and kept in the bundle as `approval` (only then), so `--bundle` replays reproduce it."""
    commits, proposal_sha = executor_chain(api, project, sha, expected_proposal)
    plan, before_tests = collect_plan(api, project, iid, proposal_sha, policy, require_level)
    outcome = collect_outcome(api, project, sha, pipeline_id, job_id, before_tests)
    diffs, truncated = _diffs(api, project, commits, proposal_sha, sha)
    branches, branches_error = _branches(api, project, sha)
    bundle = {"mr_iid": iid, "commit": sha, "source_branch": source_branch or plan.source_branch,
              "proposal_commit": proposal_sha, "commits": [_commit_info(c) for c in commits],
              "diffs": diffs, "diff_truncated": truncated is not None, "branches": branches,
              "outcome": outcome.payload()}
    if truncated is not None:
        bundle = {**bundle, "diff_truncated_reason": truncated}
    if branches_error is not None:
        bundle = {**bundle, "branches_error": branches_error}
    if plan.approval is not None:
        bundle = {**bundle, "approval": plan.approval.model_dump()}
    return bundle, plan


def change_set(bundle: Mapping[str, Any]) -> ChangeSet:
    commits = tuple(CommitInfo(sha=c.get("id", ""), title=c.get("title", ""), author_name=c.get("author_name", ""),
                               author_email=c.get("author_email", ""), committer_email=c.get("committer_email", ""))
                    for c in bundle.get("commits") or ())
    branches = bundle.get("branches")
    error = bundle.get("branches_error")
    why_cut = bundle.get("diff_truncated_reason")
    return ChangeSet(commits=commits, changes=parse_diffs(bundle.get("diffs") or []),
                     diff_truncated=bool(bundle.get("diff_truncated")),
                     diff_truncated_reason=str(why_cut) if why_cut is not None else None,
                     source_branch=str(bundle.get("source_branch") or ""),
                     branches=tuple(str(b) for b in branches) if isinstance(branches, list) else None,
                     branches_error=str(error) if error is not None else None)


def outcome_of(bundle: Mapping[str, Any]) -> Outcome | None:
    raw = bundle.get("outcome")
    return Outcome.model_validate(raw) if isinstance(raw, Mapping) else None


def approval_of(bundle: Mapping[str, Any]) -> ApprovalCheck | None:
    """The approval check a bundle carries (collected in CI for an exit ESCALATE), else None."""
    raw = bundle.get("approval")
    return ApprovalCheck.model_validate(raw) if isinstance(raw, Mapping) else None
