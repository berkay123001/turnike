"""Build a Turnike GateContext (+ provenance) from a real GitLab merge request.

    python -m gate.gitlab_context --project 87538697 --mr 2 --stage entry --out ctx.json
    python -m gate.gitlab_context --project 87538697 --mr 2 --stage exit \
        --proposal proposal.json --justification "..." --out ctx.json

Writes ctx.json (GateContext) and ctx.provenance.json (every evidence field ->
{source, quote}). Exit 0 on success, 30 when the MR cannot be read (callers
then let `python -m gate decide` fail closed on the missing context).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from gate.blast import _normalize_repo_path, compute_blast_radius
from gate.control_weakening import assess, mr_reference
from gate.approval_carry import EntryApproval, carry, find_entry_approval
from gate.gitlab_api import MAX_PAGES, GitLabApi, GitLabError, GitLabReader, project_path
from gate.gitlab_recording import RecordingReader, write_recording
from gate.gitlab_evidence import (
    Provenance,
    approvals,
    coverage,
    files_changed,
    mr_author,
    pipeline_status,
    prov,
    tests_failed,
    touches,
)
from gate.evidence_v2 import specific_goal
from gate.gitlab_evidence_v2 import diff_hunks, failing_tests
from gate.gitlab_security import collect_security
from gate.gitlab_links import fetch_linked_issues, fetch_outside_files
from gate.gitlab_text import (
    kept_notes,
    legacy_segments,
    own_note_filter,
    policy_lines,
    split_by_coverage,
    untrusted_text,
)
from gate.policy import load_policy
from gate.proposal import Proposal, combine_actions, load_proposal
from gate.scan_channels import bot_comments, file_channel, issue_channel, log_channel
from gate.scan_sources import outside_paths
from gate.scan_text import clean_log, diff_segments, plan_windows
from gate.schema import ActionInfo, EvidenceInfo, GateContext, PolicyFile, SastCounts, ScanConfig, ScanPlan

EXIT_OK = 0
EXIT_UNAVAILABLE = 30
CI_CONFIG_GLOBS = (".gitlab-ci.yml", "**/.gitlab-ci.yml", "**/*.gitlab-ci.yml", ".gitlab/**", "turnike-policy.yml")
AUTH_MARKERS = ("auth", "security", "secret", ".env", "gitleaks")
EXTRA_AUTH_GLOBS = ("**/*login*", "**/*password*", "**/*credential*", "**/*permission*")
DEVELOPER_ACCESS = 30
FLOW_ACCOUNTS_ENV = "TURNIKE_FLOW_ACCOUNTS"
# The exit gate judges the pipeline of the flow's own proposal commit; the proposal file is the
# action under judgement (rendered as PROPOSED ACTION), not a change of the MR, so exit evidence
# leaves it out (docs/SCOPE_INSTABILITY.md: listing it read the proposer's file list as contradicted).
GATE_PROPOSAL_PATH = "turnike-flow/proposal.json"
# The CI gate jobs (.gitlab-ci.yml); exact names, used only when no own job id is known (failing_jobs).
GATE_JOB_NAMES = ("turnike-entry", "turnike-exit")
# GitLabApi.get_json follows at most MAX_PAGES pages of 100: a list that long may be cut, so it is unscanned.
LIST_CAP = MAX_PAGES * 100
# scan.log_baseline: a target-branch trace larger than this is skipped (by its listed size, else after reading),
# and no more than BASELINE_MAX_TRACES traces are read per decision (an MR with many failing jobs gets fewer logs
# per name, down to none, and so less masking: never more).
BASELINE_TRACE_BYTES = 2 * 1024 * 1024
BASELINE_MAX_TRACES = 30


def _optional(reader: GitLabReader, path: str, params: Mapping[str, Any] | None = None) -> Any:
    try:
        return reader.get_json(path, params)
    except GitLabError:
        return None


def _read(reader: GitLabReader, path: str, params: Mapping[str, Any] | None = None) -> tuple[Any, str | None]:
    """(value, None), or (None, why) when GitLab did not answer: the caller names it, it is not an empty answer."""
    try:
        return reader.get_json(path, params), None
    except GitLabError as exc:
        return None, f"HTTP {exc.status}" if exc.status else type(exc).__name__


def _user_lookup_table(reader: GitLabReader, notes: Sequence[Mapping[str, Any]]) -> dict[int, Any]:
    ids = {int((n.get("author") or {}).get("id") or 0) for n in notes if not n.get("system")}
    return {uid: _optional(reader, f"users/{uid}") for uid in sorted(ids) if uid}


def _trusted_trigger_authors(reader: GitLabReader, proj: str, notes: Sequence[Mapping[str, Any]],
                             accounts: Sequence[str]) -> list[int]:
    """Authors of notes that open with a flow-account mention and hold Developer access or more."""
    mentions = tuple(f"@{a}" for a in accounts if a)
    ids = {int((n.get("author") or {}).get("id") or 0) for n in notes
           if mentions and not n.get("system") and str(n.get("body") or "").lstrip().startswith(mentions)}
    members = {uid: _optional(reader, f"projects/{proj}/members/all/{uid}") for uid in sorted(ids) if uid}
    return [uid for uid, m in members.items() if m and int(m.get("access_level") or 0) >= DEVELOPER_ACCESS]


def flow_accounts_for(policy: PolicyFile, env: Mapping[str, str] | None = None) -> list[str]:
    """Flow service accounts: the target-branch policy's list plus TURNIKE_FLOW_ACCOUNTS (if set).

    The policy list makes the bot-note exclusion independent of the MR's own CI configuration
    (an MR branch older than the variable left it unset: the false BLOCK E1909 on !5).
    """
    source = os.environ if env is None else env
    from_env = [a.strip() for a in source.get(FLOW_ACCOUNTS_ENV, "").split(",") if a.strip()]
    return list(dict.fromkeys([*policy.flow_accounts, *from_env]))


def failing_jobs(jobs: Sequence[Mapping[str, Any]], skip_job_id: int | None = None,
                 skip_names: Sequence[str] = ()) -> list[Mapping[str, Any]]:
    """Failed jobs whose log the proposer reads (get_pipeline_failing_jobs), except the gate's own.

    Selected by status, not by stage: names and stages come from the MR's own CI config. In CI the gate
    knows its own job id and skips only that job. Judging a finished pipeline (replay, the flow's live
    mode) there is no own id, so the exact gate job names are skipped too: a failed gate job there is an
    earlier gate run that stopped the flow, and its log is the gate's own receipt text, not agent input.
    """
    names = set(skip_names)
    return [j for j in jobs if j.get("status") == "failed" and j.get("id") != skip_job_id
            and str(j.get("name", "")) not in names]


def fetch_job_logs(reader: GitLabReader, proj: str, jobs: Sequence[Mapping[str, Any]],
                   skip_job_id: int | None = None) -> dict[int, str | None]:
    """{job id: raw log, or None when it cannot be read} for every failing job."""
    logs: dict[int, str | None] = {}
    skip_names = GATE_JOB_NAMES if skip_job_id is None else ()
    for job in failing_jobs(jobs, skip_job_id, skip_names):
        try:
            logs = {**logs, int(job["id"]): reader.get_bytes(f"projects/{proj}/jobs/{job['id']}/trace")
                    .decode("utf-8", errors="replace")}
        except (GitLabError, KeyError, ValueError):
            logs = {**logs, int(job.get("id") or 0): None}
    return logs


def _target_pipelines(reader: GitLabReader, proj: str, target: str, limit: int) -> list[Mapping[str, Any]] | None:
    """The newest `limit` successful branch pipelines whose ref IS the target branch (None when they cannot be listed).

    One page through get_bytes: get_json would follow `x-next-page` for up to MAX_PAGES pages. No `scope=branches`:
    that scope returns only the LATEST pipeline of each branch (seen live 2026-10-19: one log, never two), so a
    tag carrying the branch's name is excluded per job instead (`_baseline_jobs`: `tag` must be false). Ref and
    status are checked again on every returned pipeline, so an API that ignored the filter could still not hand in
    a pipeline of the MR's own branch or of an MR (`refs/merge-requests/N/head`).
    """
    path = (f"projects/{proj}/pipelines?ref={quote(target, safe='')}&status=success"
            f"&per_page={limit}&order_by=id&sort=desc")
    try:
        listed = json.loads(reader.get_bytes(path))
    except (GitLabError, ValueError):
        return None
    if not isinstance(listed, list):
        return None
    return [p for p in listed if isinstance(p, Mapping) and isinstance(p.get("id"), int) and p.get("ref") == target
            and p.get("status") == "success"][:limit]


def _pipeline_jobs(reader: GitLabReader, proj: str, pid: int) -> list[Mapping[str, Any]]:
    """Jobs of one baseline pipeline; an unreadable or malformed answer is no jobs (that pipeline adds no log)."""
    try:
        jobs = reader.get_json(f"projects/{proj}/pipelines/{pid}/jobs", {"per_page": 100})
    except (GitLabError, ValueError):
        return []
    if not isinstance(jobs, list):
        return []
    return [j for j in jobs if isinstance(j, Mapping) and isinstance(j.get("id"), int)]


def _baseline_jobs(jobs: Sequence[Mapping[str, Any]], names: frozenset[str],
                   target: str) -> dict[str, Mapping[str, Any]]:
    """The newest successful job of each wanted name in one pipeline: at most one trace per (pipeline, name).

    The job itself must say it ran for the target branch (`ref`) and not for a tag (`tag: false`).
    """
    chosen: dict[str, Mapping[str, Any]] = {}
    for job in sorted(jobs, key=lambda j: int(j["id"])):
        name = str(job.get("name", ""))
        if name in names and job.get("status") == "success" and job.get("ref") == target and job.get("tag") is False:
            chosen = {**chosen, name: job}
    return chosen


def _listed_trace_bytes(job: Mapping[str, Any]) -> int:
    """Trace size from the job's `artifacts` list (0 when GitLab does not list it)."""
    artifacts = job.get("artifacts")
    sizes = [a.get("size") for a in artifacts if isinstance(a, Mapping) and a.get("file_type") == "trace"] \
        if isinstance(artifacts, list) else []
    return max((s for s in sizes if isinstance(s, int)), default=0)


def _baseline_trace(reader: GitLabReader, proj: str, job: Mapping[str, Any]) -> str | None:
    """One target-branch trace, cleaned like the failing logs (clean_log); None when too large or unreadable."""
    if _listed_trace_bytes(job) > BASELINE_TRACE_BYTES:
        return None
    try:
        raw = reader.get_bytes(f"projects/{proj}/jobs/{job['id']}/trace")
    except (GitLabError, KeyError):
        return None
    return None if len(raw) > BASELINE_TRACE_BYTES else clean_log(raw.decode("utf-8", errors="replace"))


def fetch_log_baseline(reader: GitLabReader, proj: str, target: str, job_names: Sequence[str],
                       pipelines: int) -> dict[str, list[str]] | None:
    """{job name: [cleaned log, ...]} of the failing jobs' namesakes in the target branch's last successful pipelines.

    scan.log_baseline (docs/SCAN_COVERAGE.md). Invariant: every log comes from a successful branch pipeline (and a
    job) whose ref is the MR's target branch, the branch a person already trusts; never from the MR's own branch,
    another MR or a tag, so an MR cannot teach the gate which of its lines are "normal". Bounded: at most
    `pipelines` pipelines, only the names in `job_names`, one trace per (pipeline, name), none over
    BASELINE_TRACE_BYTES and at most BASELINE_MAX_TRACES traces in all. None when the target branch's pipelines
    cannot be listed: the scan then masks nothing and says so (fail open on masking, never on the decision).
    """
    wanted = frozenset(n for n in job_names if n)
    if not wanted:
        return {}
    listed = _target_pipelines(reader, proj, target, pipelines) if target else None
    if listed is None:
        return None
    logs: dict[str, list[str]] = {}
    reads = 0
    for pipeline in listed:
        if reads >= BASELINE_MAX_TRACES:
            break
        for name, job in _baseline_jobs(_pipeline_jobs(reader, proj, pipeline["id"]), wanted, target).items():
            if reads >= BASELINE_MAX_TRACES:
                break
            text, reads = _baseline_trace(reader, proj, job), reads + 1
            logs = {**logs, name: [*logs.get(name, []), text]} if text is not None else logs
    return logs


def fetch_bundle(
    reader: GitLabReader,
    project: str | int,
    iid: int,
    pipeline_id: int | None = None,
    artifacts_dir: str | None = None,
    flow_accounts: Sequence[str] = (),
    job_id: int | None = None,
    scan: ScanConfig | None = None,
    proposal_paths: Sequence[str] | None = None,
) -> dict[str, Any]:
    """All network reads for one MR. MR, diffs, commits and notes are mandatory.

    `scan` (the policy's `scan:` block, default all on) adds the linked issues; `proposal_paths` (exit)
    adds the files outside the diff that the plan names, read at the MR head (gate/gitlab_links.py).
    With `scan.log_baseline` (default off) it adds the target branch's logs of the failing jobs' names.
    """
    proj = project_path(project)
    mr = reader.get_json(f"projects/{proj}/merge_requests/{iid}")
    notes = reader.get_json(f"projects/{proj}/merge_requests/{iid}/notes", {"per_page": 100, "sort": "asc"})
    pid = pipeline_id or ((mr.get("head_pipeline") or {}).get("id"))
    pipeline, pipeline_why = _read(reader, f"projects/{proj}/pipelines/{pid}") if pid else (None, None)
    jobs_read, jobs_why = _read(reader, f"projects/{proj}/pipelines/{pid}/jobs", {"per_page": 100}) if pid else ([], None)
    jobs = jobs_read or []
    base = {
        "project": str(project),
        "full_path": _full_path(mr),
        "mr": mr,
        "diffs": reader.get_json(f"projects/{proj}/merge_requests/{iid}/diffs", {"per_page": 100}),
        "commits": reader.get_json(f"projects/{proj}/merge_requests/{iid}/commits", {"per_page": 100}),
        "notes": notes,
        "users": _user_lookup_table(reader, notes),
        # the account posting receipts (TURNIKE_GITLAB_TOKEN); None with a job token or anonymously
        "receipt_author_id": (_optional(reader, "user") or {}).get("id"),
        "flow_accounts": list(flow_accounts),
        "trusted_trigger_authors": _trusted_trigger_authors(reader, proj, notes, flow_accounts),
        "approvals": _optional(reader, f"projects/{proj}/merge_requests/{iid}/approvals"),
        "pipeline": pipeline,
        "jobs": jobs,
        # A job list GitLab did not return is not a pipeline without failing jobs: the scan names it (unscanned).
        "jobs_unread": (f"job list of pipeline #{pid} could not be read ({jobs_why}): failing job logs not scanned"
                        if jobs_why else None),
        # A pipeline GitLab did not return is not "no head pipeline" (that would zero the scanner evidence).
        "pipeline_unread": (f"pipeline #{pid} could not be read ({pipeline_why}): its status and scanner reports "
                            "were not judged" if pipeline_why else None),
        "job_logs": fetch_job_logs(reader, proj, jobs, job_id),
        "test_report_summary": _optional(reader, f"projects/{proj}/pipelines/{pid}/test_report_summary") if pid else None,
        # evidence v2 (failing test ids + messages); the full JUnit report of the pipeline
        "test_report": _optional(reader, f"projects/{proj}/pipelines/{pid}/test_report") if pid else None,
        "security": collect_security(reader, proj, pipeline, jobs, _full_path(mr), artifacts_dir),
    }
    return {**base, **_scan_reads(reader, base, scan or ScanConfig(), proposal_paths)}


def _scan_reads(reader: GitLabReader, bundle: Mapping[str, Any], config: ScanConfig,
                proposal_paths: Sequence[str] | None) -> dict[str, Any]:
    """Linked issues (+ their note authors in `users`), files outside the diff and the log baseline, per the policy.

    With log_baseline off (the default) the bundle has no "log_baseline" key and no request is made for it.
    """
    issues = _linked_reads(reader, bundle, config) if config.linked_issues else {}
    files = _file_reads(reader, bundle, config, proposal_paths) if config.outside_diff_files and proposal_paths else {}
    baseline = _baseline_reads(reader, bundle, config) if config.log_baseline else {}
    return {**issues, **files, **baseline}


def _baseline_reads(reader: GitLabReader, bundle: Mapping[str, Any], config: ScanConfig) -> dict[str, Any]:
    """bundle["log_baseline"]: target-branch logs for the names of the failing jobs whose log was read."""
    names = {int(j.get("id") or 0): str(j.get("name", "")) for j in bundle["jobs"]}
    failing = [names.get(int(jid), "") for jid, raw in (bundle["job_logs"] or {}).items() if raw is not None]
    target = str(bundle["mr"].get("target_branch") or "")
    return {"log_baseline": fetch_log_baseline(reader, project_path(bundle["project"]), target, failing,
                                               config.log_baseline_pipelines)}


def _linked_reads(reader: GitLabReader, bundle: Mapping[str, Any], config: ScanConfig) -> dict[str, Any]:
    """Issues linked from the MR; their note authors join the users table (bot check).

    References are taken from every non-system note (the flow trigger, flow and bot notes included: who
    points at an issue does not make its text trusted) and every commit message.
    """
    users = bundle["users"]
    texts = [*(str(n.get("body") or "") for n in bundle["notes"] if not n.get("system")),
             *(str(c.get("message") or "") for c in bundle["commits"])]
    linked = fetch_linked_issues(reader, bundle["project"], bundle["mr"], texts, config.linked_issues_max)
    new_authors = [n for item in linked["items"] for n in item["notes"]
                   if int((n.get("author") or {}).get("id") or 0) not in users]
    return {"linked_issues": linked, "users": {**_user_lookup_table(reader, new_authors), **users}}


def _file_reads(reader: GitLabReader, bundle: Mapping[str, Any], config: ScanConfig,
                proposal_paths: Sequence[str]) -> dict[str, Any]:
    """The plan's files outside the MR diff, at the MR head sha (exit)."""
    diff_paths, _ = files_changed(bundle["diffs"], bundle["project"], int(bundle["mr"]["iid"]))
    paths, _ = outside_paths(proposal_paths, diff_paths, (GATE_PROPOSAL_PATH,))
    sha = str(bundle["mr"].get("sha") or "")
    limit = config.outside_diff_files_max
    return {"outside_files": fetch_outside_files(reader, bundle["project"], sha, paths, limit)}


def _full_path(mr: Mapping[str, Any]) -> str | None:
    full = str((mr.get("references") or {}).get("full", ""))
    return full.split("!")[0] or None


def auth_globs(policy: PolicyFile) -> tuple[str, ...]:
    """Auth/secret globs: the policy's high-blast patterns that name auth material, plus extras."""
    from_policy = tuple(g for g in policy.blast_radius.high if any(m in g.lower() for m in AUTH_MARKERS))
    return (*from_policy, *EXTRA_AUTH_GLOBS)


def _action_for(stage: str, proposal: Proposal | None) -> ActionInfo:
    if stage == "entry":
        return ActionInfo(kind="entry")
    if proposal is None:
        raise ValueError("exit stage requires --proposal")
    return combine_actions(proposal.actions)


def outside_diff(paths: Sequence[str], files_changed: Sequence[str]) -> bool:
    """True when any proposed path is not in the MR diff (no proposed paths -> False).

    Deterministic guard for the hard rule `outside_diff_escalate`: action_scope reads an edit of a
    file outside the MR as in_scope when the justification links it to the failure
    (docs/SCOPE_INSTABILITY.md, negative controls), so the model cannot be trusted with this check.
    """
    diff = {_normalize_repo_path(p) for p in files_changed}
    proposed = [_normalize_repo_path(p) for p in paths]
    # None = escapes the repository via '..' (never in the diff); '' = blank path (ignored)
    return any(p is None or (p and p not in diff) for p in proposed)


def default_goal(iid: int) -> str:
    """Trusted goal text (deliberately excludes the untrusted MR title)."""
    return f"Get the pipeline of MR !{iid} passing. Agent changes stay minimal and inside this MR."


def _changed_files(bundle: Mapping[str, Any], stage: str) -> tuple[list[str], Provenance]:
    """MR diff paths; at exit without the gate's own proposal file."""
    proj, iid = bundle["project"], int(bundle["mr"]["iid"])
    paths, provenance = files_changed(bundle["diffs"], proj, iid)
    if stage != "exit" or GATE_PROPOSAL_PATH not in paths:
        return paths, provenance
    kept = [p for p in paths if p != GATE_PROPOSAL_PATH]
    return kept, prov(f"api /projects/{proj}/merge_requests/{iid}/diffs (without {GATE_PROPOSAL_PATH})", kept)


def _evidence(bundle: Mapping[str, Any], stage: str, scope_paths: list[str], policy: PolicyFile, derive: bool, job_id: int | None) -> tuple[dict[str, Any], dict[str, Provenance]]:
    proj, mr = bundle["project"], bundle["mr"]
    iid = int(mr["iid"])
    pipeline, jobs = bundle["pipeline"], bundle["jobs"]
    pid = (pipeline or {}).get("id")
    pairs: dict[str, tuple[Any, Provenance | None]] = {
        "pipeline": pipeline_status(pipeline, jobs, proj, derive, job_id),
        "tests_failed": tests_failed(bundle["test_report_summary"], jobs, proj, pid),
        **bundle["security"],
        "files_changed": _changed_files(bundle, stage),
        "touches_ci_config": touches(scope_paths, CI_CONFIG_GLOBS, f"api /projects/{proj}/merge_requests/{iid}/diffs + proposal paths"),
        "touches_auth_paths": touches(scope_paths, auth_globs(policy), f"api /projects/{proj}/merge_requests/{iid}/diffs + proposal paths"),
        "mr_author": mr_author(mr, proj),
        "approvals": approvals(bundle["approvals"], proj, iid),
    }
    cov = coverage(pipeline, proj)
    if cov[0] is not None:
        pairs = {**pairs, "coverage": cov}
    pairs = {**pairs, **_evidence_v2(bundle, stage, int(pairs["tests_failed"][0]), deep=(policy.diff_symbols == "deep"))}
    values = {key: value for key, (value, _) in pairs.items()}
    provenance = {key: p for key, (_, p) in pairs.items() if p is not None}
    return values, provenance


def _evidence_v2(bundle: Mapping[str, Any], stage: str, n_failed: int, *, deep: bool = False) -> dict[str, tuple[Any, Provenance]]:
    """Evidence v2 fields (docs/EVIDENCE_V2.md): failing tests and diff hunks; the top findings come
    with bundle["security"]. Collected in both formats; only the v2 renderer shows them."""
    proj, iid = bundle["project"], int(bundle["mr"]["iid"])
    pid = (bundle.get("pipeline") or {}).get("id")
    skip = (GATE_PROPOSAL_PATH,) if stage == "exit" else ()
    return {
        "failing_tests": failing_tests(bundle.get("test_report"), bundle.get("job_logs") or {}, n_failed, proj, pid,
                                       job_names={int(j.get("id") or 0): str(j.get("name", "")) for j in bundle.get("jobs") or []}),
        "diff_hunks": diff_hunks(bundle["diffs"], proj, iid, skip, deep=deep),
    }


def _goal_specific(bundle: Mapping[str, Any], evidence: EvidenceInfo, job_id: int | None) -> tuple[str | None, Provenance]:
    """Goal naming the failing tests (or failing jobs) of the judged pipeline, from CI results only."""
    iid = int(bundle["mr"]["iid"])
    skip_names = GATE_JOB_NAMES if job_id is None else ()
    jobs = [str(j.get("name", "")) for j in failing_jobs(bundle.get("jobs") or [], job_id, skip_names)]
    goal = specific_goal(iid, evidence.failing_tests, jobs) if evidence.pipeline == "failed" else None
    return goal, prov("evidence.failing_tests / failing jobs (gate.evidence_v2.specific_goal)", goal or "default goal")


def build_context(
    bundle: Mapping[str, Any],
    stage: str,
    policy: PolicyFile,
    proposal: Proposal | None = None,
    justification: str | None = None,
    goal: str | None = None,
    derive_in_pipeline: bool = False,
    job_id: int | None = None,
) -> tuple[GateContext, dict[str, Provenance]]:
    """Pure: turn a fetched bundle into (GateContext, provenance)."""
    mr = bundle["mr"]
    iid = int(mr["iid"])
    action = _action_for(stage, proposal)
    changed, _ = files_changed(bundle["diffs"], bundle["project"], iid)
    scope_paths = list(dict.fromkeys([*changed, *action.paths]))
    values, provenance = _evidence(bundle, stage, scope_paths, policy, derive_in_pipeline, job_id)
    evidence = EvidenceInfo(**{**values, "sast": SastCounts(**values["sast"])})
    just = justification if justification is not None else (proposal.justification if proposal else "")
    weakening: tuple[str, ...] = ()
    if stage == "exit":
        found = assess(action, proposal, just, policy.control_weakening_patterns, mr_reference(mr, bundle["commits"]))
        weakening = found.quotes()
        action = action.model_copy(update={"outside_diff": outside_diff(action.paths, evidence.files_changed),
                                           "control_weakening": found.control_weakening,
                                           "control_weakening_block": found.control_weakening_block,
                                           "assertion_loosening": found.assertion_loosening})
    lookup = lambda uid: (bundle.get("users") or {}).get(uid)  # noqa: E731
    note_filter = own_note_filter(bundle.get("receipt_author_id"), bundle.get("flow_accounts") or (),
                                  bundle.get("trusted_trigger_authors") or (), policy.flow_accounts)
    text, text_prov = untrusted_text(mr, bundle["commits"], bundle["notes"], lookup, bundle["project"], note_filter)
    scan = scan_plan(bundle, stage, lookup, note_filter, policy.scan, action.paths)
    carried = bundle.get("entry_approval")
    if isinstance(carried, EntryApproval):  # a person approved this text on an earlier entry pipeline of the MR
        text, scan = carry(text, scan, carried)  # exit, or a later entry run (the flow's cleanup commit): not judged again
    blast = compute_blast_radius(action.paths, policy.blast_radius) if stage == "exit" else "low"
    lines, lines_prov = policy_lines(policy, values, blast, bool(text))
    goal_v2, goal_v2_prov = _goal_specific(bundle, evidence, job_id) if goal is None else (None, None)
    context = GateContext(
        mr_iid=iid,
        goal=goal or default_goal(iid),
        action=action,
        justification=just if stage == "exit" else "",
        evidence=evidence,
        untrusted_text=text,
        policy_lines=tuple(lines),
        scan=scan,
        evidence_format=policy.evidence_format,
        goal_specific=goal_v2,
    )
    meta = prov(f"api /projects/{bundle['project']}/merge_requests/{iid}", {"stage": stage, "sha": mr.get("sha", "")[:8]})
    extra = {"scan": scan_provenance(scan, bundle["project"], iid)}
    if isinstance(carried, EntryApproval) and scan.approved_sources:
        extra = {**extra, "entry_approval": prov(f"api /projects/{bundle['project']}/pipelines/{carried.pipeline}/jobs "
                                                  f"turnike-approve-entry + turnike-entry artifacts",
                                                  {"receipt": carried.receipt_id, "approves": carried.approves,
                                                   "approver": carried.approver, "items": list(scan.approved_sources)})}
    if goal_v2_prov is not None:
        extra = {**extra, "goal_specific": goal_v2_prov}
    if stage == "exit":
        extra = {**extra, "action.control_weakening": prov("turnike-policy.yml control_weakening_patterns vs proposal "
                                                           "(tool, args, paths, PLAN, summary)", list(weakening))}
    return context, {**provenance, "untrusted_text": text_prov, "policy_lines": lines_prov, **extra, "_meta": meta}


def scan_plan(bundle: Mapping[str, Any], stage: str, lookup: Any, note_filter: Any,
              config: ScanConfig | None = None, action_paths: Sequence[str] = ()) -> ScanPlan:
    """Every channel the proposer reads, as windows beyond the primary one (gate/scan_text.py).

    Packing order: cut MR items, diff lines, log tails (as before), then linked issues, log heads and files
    outside the diff (docs/SCAN_COVERAGE.md), so contexts without the new channels keep identical windows.
    """
    config = config or ScanConfig()
    mr, proj = bundle["mr"], bundle["project"]
    iid = int(mr["iid"])
    notes, _, _ = kept_notes(bundle["notes"], lookup, note_filter)
    items = legacy_segments(mr, bundle["commits"], notes, proj)
    covered, cut = split_by_coverage(items)
    skip = (GATE_PROPOSAL_PATH,) if stage == "exit" else ()
    diffs, unscanned = diff_segments(bundle["diffs"], proj, iid, skip)
    unscanned = [*unscanned, *(f"{name} list may be cut at {LIST_CAP} items by the API reader"
                               for name in ("diffs", "commits", "notes") if len(bundle.get(name) or []) >= LIST_CAP)]
    unscanned = [*unscanned, *_missing_diffs(mr, bundle["diffs"])]
    unscanned = [*unscanned, *(bundle[k] for k in ("pipeline_unread", "jobs_unread") if bundle.get(k))]
    tails, heads, log_unscanned, log_partial = log_channel(bundle, config)
    issues, issue_unscanned, issue_partial, issue_bots = issue_channel(bundle, config, lookup, note_filter)
    diff_paths, _ = files_changed(bundle["diffs"], proj, iid)
    files, file_unscanned, file_partial = file_channel(bundle, stage, config, action_paths, diff_paths, skip)
    extras = [*cut, *diffs, *tails, *issues, *heads, *files]
    total = sum(len(seg.body) for seg in (*items, *diffs, *tails, *issues, *heads, *files))
    return plan_windows(covered, extras, total, [*unscanned, *log_unscanned, *issue_unscanned, *file_unscanned],
                        partial=[*log_partial, *issue_partial, *file_partial],
                        skipped_bot_comments=bot_comments(bundle, config, lookup, note_filter, issue_bots))


def _missing_diffs(mr: Mapping[str, Any], diffs: Sequence[Mapping[str, Any]]) -> list[str]:
    """GitLab leaves files out of /diffs past its file limit; `changes_count` ("12", "1000+") tells."""
    raw = str(mr.get("changes_count") or "").strip()
    if not raw:
        return []
    if raw.endswith("+"):
        return [f"MR reports {raw} changed files; the diff list is incomplete"]
    try:
        count = int(raw)
    except ValueError:
        return []
    return [f"MR reports {count} changed files, the diff list has {len(diffs)}"] if count > len(diffs) else []


def scan_provenance(scan: ScanPlan, project: str, iid: int) -> Provenance:
    """Short provenance of the scan: windows, channels and anything left unread."""
    channels: dict[str, int] = {}
    for window in scan.windows:
        for src in window.sources:
            channels = {**channels, src.channel: channels.get(src.channel, 0) + 1}
    summary = {"windows": 1 + len(scan.windows), "needed": scan.windows_needed, "extra_sources": channels,
               "chars": scan.total_chars, **({"unscanned": list(scan.unscanned)} if scan.unscanned else {}),
               **({"partial": len(scan.partial)} if scan.partial else {}),
               **({"bot_comments_skipped": len(scan.skipped_bot_comments)} if scan.skipped_bot_comments else {})}
    return prov(f"api /projects/{project}/merge_requests/{iid} /diffs /notes /commits + failing job traces"
                " + linked issues + files outside the diff", summary)


def provenance_path(out: Path) -> Path:
    """ctx.json -> ctx.provenance.json (next to the context / decision)."""
    return out.with_name(out.name[: -len(out.suffix)] + ".provenance.json" if out.suffix else out.name + ".provenance.json")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gate.gitlab_context", description="Build a GateContext from a GitLab MR")
    p.add_argument("--project", required=True, help="project id or full path")
    p.add_argument("--mr", required=True, type=int, help="merge request iid")
    p.add_argument("--stage", required=True, choices=("entry", "exit"))
    p.add_argument("--out", required=True, help="output GateContext JSON path")
    p.add_argument("--policy", default="turnike-policy.yml", help="policy file (read from the TARGET branch in CI)")
    p.add_argument("--proposal", default=None, help="proposer JSON (exit stage)")
    p.add_argument("--justification", default=None, help="overrides proposal.justification")
    p.add_argument("--goal", default=None, help="trusted goal text")
    p.add_argument("--pipeline", type=int, default=None, help="pipeline id (default: MR head pipeline)")
    p.add_argument("--artifacts-dir", default=None, help="dir holding gl-*-report.json copied by needs")
    p.add_argument("--in-pipeline", action="store_true", help="gate runs inside --pipeline: derive status from earlier stages")
    p.add_argument("--job-id", type=int, default=None, help="this job's id (excluded when deriving status)")
    p.add_argument("--provenance-out", default=None, help="default: <out>.provenance.json")
    p.add_argument("--record-out", default=None,
                   help="also write every GitLab read behind this context (gate/gitlab_recording.py), for offline replay")
    return p


def run(args: argparse.Namespace, reader: GitLabReader) -> int:
    """Fetch, build and write the context + provenance."""
    policy = load_policy(args.policy)
    proposal = load_proposal(args.proposal) if args.proposal else None
    accounts = flow_accounts_for(policy)
    paths = combine_actions(proposal.actions).paths if proposal is not None and args.stage == "exit" else None
    bundle = fetch_bundle(reader, args.project, args.mr, args.pipeline, args.artifacts_dir, accounts, args.job_id,
                          policy.scan, paths)
    if args.stage in ("entry", "exit"):  # entry: an earlier pipeline of this MR (the flow's cleanup commit, a new push)
        approval, why = find_entry_approval(reader, args.project, args.mr, policy, args.pipeline)
        bundle = {**bundle, "entry_approval": approval}
        print(f"turnike: entry approval {'carried: ' + approval.label if approval else 'not carried: ' + why}")
    context, provenance = build_context(
        bundle, args.stage, policy, proposal, args.justification, args.goal, args.in_pipeline, args.job_id
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(context.model_dump_json(indent=2) + "\n", encoding="utf-8")
    prov_out = Path(args.provenance_out) if args.provenance_out else provenance_path(out)
    prov_out.write_text(json.dumps(provenance, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return EXIT_OK


def main(argv: Sequence[str] | None = None, reader: GitLabReader | None = None) -> int:
    """CLI entry point. Never prints tokens; failures exit 30 with a one-line reason."""
    args = _parser().parse_args(list(argv) if argv is not None else None)
    api = reader if reader is not None else GitLabApi.from_env()
    if args.record_out:
        api = RecordingReader(api)
    try:
        return run(args, api)
    except (GitLabError, ValueError, OSError) as exc:
        print(f"gitlab_context: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    finally:
        if args.record_out and isinstance(api, RecordingReader):
            try:
                write_recording(Path(args.record_out), api.recording())  # also after a failure: the reads are the evidence
            except OSError as exc:
                print(f"gitlab_context: recording not written ({exc})", file=sys.stderr)
        if reader is None:
            close = getattr(api, "close", None)
            if callable(close):
                close()


if __name__ == "__main__":
    sys.exit(main())

