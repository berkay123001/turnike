"""Deterministic glue the Duo flow runs through `run_command` (no LLM involved).

    python -m gate.flow_gate entry      # waits for the CI entry decision, writes turnike-flow/entry.route
    python -m gate.flow_gate exit       # publishes turnike-flow/proposal.json, waits for the CI exit decision
                                        # (+ opt-in: a person's turnike-approve of an ESCALATE, flow_approval.py)
    python -m gate.flow_gate summary    # writes turnike-flow/summary.md, removes the proposal file
    python -m gate.flow_gate cleanup    # exit not ALLOW: removes the proposal file from the MR branch
    python -m gate.flow_gate verify     # after the executor: waits for the CI verify decision on its commit

Platform facts this module is built around (GitLab.com, duo-cli 9.x, 2026-10-15):

* `run_command` answers "Exit code: N\\n<stdout>", so a router cannot match the bare word. Each
  stage therefore writes the word, with no newline, to turnike-flow/<stage>.route and the flow
  routes on a `read_file` of that file (read_file returns the file content as is).
* Commands started by the flow get no GitLab token (the executor scrubs GITLAB_TOKEN,
  GITLAB_OAUTH_TOKEN, ...) and the sandbox reaches only localhost and gitlab.com. The project is
  public, so reads are anonymous; the only write is `git push` of the proposal commit, through the
  checkout's own remote. Notes are posted by the flow's `create_merge_request_note` step and the
  Turnike Receipts by the CI gate jobs (TURNIKE_GITLAB_TOKEN).
* The flow's file tools refuse .gitignored paths, hence turnike-flow/ (not .turnike/).
* The model is reached from CI only: `turnike-entry` decides on every MR pipeline, `turnike-exit`
  decides on the pipeline of the proposal commit. The flow waits for those records, checks that the
  exit record gated exactly this proposal, and fails closed (ESCALATE) on anything else. When
  TURNIKE_ENDPOINT is set in the flow environment the stage decides live instead.

* The executor (an LLM with edit_file in the workspace) runs between exit and verify and can rewrite anything
  under turnike-flow/ (external audit, 2026-10-20, finding 6). So every stage result the summary note reports
  (<stage>.decision.json, <stage>.approval.json, entry.sha, approved.json) is also written to the trusted state
  outside the workspace (gate/flow_state.py), the note reads only that copy, a missing copy renders as "not run",
  and the summary step rewrites mr_url.txt from the API and summary.md from trusted inputs right before the
  flow's summary_target / summary_body steps read them. Every stage starts by resetting its own route to the
  fail-closed word; exit also removes verify.route so the executor's successor starts without one.

stdout carries only the decision word (useful in the session log); diagnostics go to
turnike-flow/flow_gate.log.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote

from gate import cli as gate_cli
from gate import flow_approval
from gate.flow_state import drop_state, read_trusted, trusted_state, write_state
from gate.gitlab_api import GitLabApi, GitLabError, project_path, transient
from gate.flow_verify import remember_proposal, verify_head
from gate.gitlab_context import build_context, fetch_bundle, flow_accounts_for
from gate.policy import load_policy
from gate.proposal import combine_actions, load_proposal
from gate.receipt_design import _inline as inline_text
from gate.render_note import _guard_quick_actions as guard_quick_actions

WORKDIR = Path("turnike-flow")
PROPOSAL = WORKDIR / "proposal.json"
APPROVED = "approved.json"  # workspace copy: the executor's plan; trusted copy: what the summary checks against
MR_BRANCH = WORKDIR / "mr_branch.txt"
MR_URL = WORKDIR / "mr_url.txt"  # read by the flow's summary_target step; written from the API at entry and at summary
SUMMARY = WORKDIR / "summary.md"  # read by the flow's summary_body step
UNREACHABLE_ENDPOINT = "https://turnike-endpoint-not-configured.invalid"
DECISIONS = ("ALLOW", "ESCALATE", "BLOCK")
FAIL_CLOSED = "ESCALATE"
MR_URL_RE = re.compile(r"/-/merge_requests/(\d+)")
MR_IID_RE = re.compile(r"MergeRequest IID:\s*(\d+)", re.IGNORECASE)
COMMIT_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")  # SHA-1 or SHA-256 object id
CI_JOBS = {"entry": "turnike-entry", "exit": "turnike-exit", "verify": "turnike-verify"}
VERIFY_WAIT_S = 540.0  # verify only; SKIP (gate.flow_verify): verify not configured or no executor commit
PROPOSAL_COMMIT = "turnike: proposal for the exit gate"
CLEANUP_COMMIT = "turnike: remove the exit-gate proposal file"
FINISHED = ("success", "failed")
GAVE_UP = ("canceled", "skipped", "manual")
WAIT_S = 480.0
POLL_S = 15.0

_clock = time.monotonic  # the exit step's elapsed time bounds the approval wait (tests replace it)

Decider = Callable[[Sequence[str]], int]
Git = Callable[[Sequence[str]], str]
Sleep = Callable[[float], None]


class FlowGateError(RuntimeError):
    """A stage could not reach a trustworthy decision; the caller fails closed."""


def resolve_mr_iid(env: Mapping[str, str]) -> int | None:
    """MR iid from AI_FLOW_CONTEXT, the goal's "Context: {MergeRequest IID: N}" or an MR URL."""
    raw = env.get("AI_FLOW_CONTEXT", "")
    try:
        ctx = json.loads(raw) if raw else {}
    except ValueError:
        ctx = {}
    if isinstance(ctx, dict) and ctx.get("iid") and ("source_branch" in ctx or "merge_request" in str(ctx.get("web_url", ""))):
        return int(ctx["iid"])
    for name in ("DUO_WORKFLOW_GOAL", "AI_FLOW_GOAL", "AI_FLOW_INPUT", "AI_FLOW_CONTEXT"):
        value = env.get(name, "")
        match = MR_IID_RE.search(value) or MR_URL_RE.search(value)
        if match:
            return int(match.group(1))
    return None


def resolve_project(env: Mapping[str, str]) -> str | None:
    """Project id from the flow job environment (CI_PROJECT_ID is not passed into the sandbox)."""
    return env.get("CI_PROJECT_ID") or env.get("DUO_WORKFLOW_PROJECT_ID") or None


def fetch_target_policy(api: Any, project: str, target_branch: str, dest: Path) -> Path:
    """Policy comes from the MR's TARGET branch, never from the MR's own copy.

    The branch is resolved to its head commit through the branches endpoint, which never answers with a tag,
    and the file is read at that commit: `?ref=<branch name>` resolves like git, where a tag named like the
    branch wins (as ci/turnike-gate.sh fetching refs/heads/<target>). No commit id, no policy."""
    proj = project_path(project)
    branch = api.get_json(f"projects/{proj}/repository/branches/{quote(target_branch, safe='')}")
    commit = branch.get("commit") if isinstance(branch, dict) else None
    head = str(commit.get("id") or "") if isinstance(commit, dict) else ""
    if not COMMIT_SHA_RE.fullmatch(head):
        raise FlowGateError(f"cannot resolve the head commit of target branch {target_branch!r}")
    raw = api.get_bytes(f"projects/{proj}/repository/files/turnike-policy.yml/raw?ref={head}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return dest


def _pipeline_for_sha(api: Any, project: str, iid: int, sha: str) -> dict[str, Any] | None:
    pipelines = api.get_json(f"projects/{project_path(project)}/merge_requests/{iid}/pipelines")
    matching = [p for p in pipelines or [] if p.get("sha") == sha]
    return max(matching, key=lambda p: p.get("id", 0)) if matching else None


def ci_record(api: Any, project: str, iid: int, sha: str, stage: str) -> tuple[str, dict[str, Any] | None, int | None]:
    """One look at the CI gate job for `sha`: ("wait" | "done" | "gone", record, job id)."""
    pipeline = _pipeline_for_sha(api, project, iid, sha)
    if pipeline is None:
        return "wait", None, None
    proj = project_path(project)
    jobs = api.get_json(f"projects/{proj}/pipelines/{pipeline['id']}/jobs", {"per_page": 100})
    job = next((j for j in jobs or [] if j.get("name") == CI_JOBS[stage]), None)
    if job is None:
        return ("gone", None, None) if pipeline.get("status") in (*FINISHED, *GAVE_UP) else ("wait", None, None)
    if job.get("status") in GAVE_UP:
        return "gone", None, job.get("id")
    if job.get("status") not in FINISHED:
        return "wait", None, job.get("id")
    name = f"decisions/{stage}-{iid}-{pipeline['id']}.json"
    record = json.loads(api.get_bytes(f"projects/{proj}/jobs/{job['id']}/artifacts/{name}"))
    return "done", record, job.get("id")


def wait_for_ci_record(api: Any, project: str, iid: int, sha: str, stage: str, sleep: Sleep,
                       wait_s: float = WAIT_S, poll_s: float = POLL_S) -> tuple[dict[str, Any], int | None]:
    """Poll until the CI gate job for `sha` has a record; raises FlowGateError when it never comes.

    A transient API failure during one poll (GitLab ReadTimeout, 429, 5xx) counts as 'wait', inside the same budget:
    live run 5 on !12 lost its exit step to a single ReadTimeout on the jobs endpoint."""
    waited = 0.0
    while True:
        try:
            state, record, job_id = ci_record(api, project, iid, sha, stage)
        except GitLabError as exc:
            if not transient(exc):
                raise
            _log(f"{stage}: CI record poll failed, retrying ({str(exc)[:160]})")
            state, record, job_id = "wait", None, None
        if state == "done" and record is not None:
            return record, job_id
        if state == "gone" or waited >= wait_s:
            raise FlowGateError(f"no CI {stage} decision for {sha[:8]} ({state} after {int(waited)} s)")
        sleep(poll_s)
        waited += poll_s


def decide_live(
    api: Any, project: str, iid: int, stage: str, policy_path: Path, env: Mapping[str, str], decider: Decider,
    proposal_path: Path | None = None,
) -> dict[str, Any]:
    """Build the context and run `gate decide` against TURNIKE_ENDPOINT (fails closed inside the CLI)."""
    policy = load_policy(policy_path)
    proposal = load_proposal(proposal_path) if proposal_path else None
    # Same collector as CI: every channel the proposer reads, windowed; flow accounts, the `scan:` settings and
    # (exit) the plan's paths for the files outside the diff, exactly as gate.gitlab_context.run passes them.
    paths = combine_actions(proposal.actions).paths if proposal is not None and stage == "exit" else None
    bundle = fetch_bundle(api, project, iid, flow_accounts=flow_accounts_for(policy, env), scan=policy.scan,
                          proposal_paths=paths)
    context, provenance = build_context(bundle, stage, policy, proposal)
    ctx_path = WORKDIR / f"{stage}.context.json"
    out = WORKDIR / f"{stage}.live.json"
    ctx_path.write_text(context.model_dump_json(indent=2), encoding="utf-8")
    (WORKDIR / f"{stage}.provenance.json").write_text(json.dumps(provenance, indent=2), encoding="utf-8")
    endpoint = env.get("TURNIKE_ENDPOINT") or UNREACHABLE_ENDPOINT
    decider(["decide", "--context", str(ctx_path), "--policy", str(policy_path), "--stage", stage,
             "--endpoint", endpoint, "--out", str(out), "--provenance", str(WORKDIR / f"{stage}.provenance.json")])
    return json.loads(out.read_text(encoding="utf-8"))


def run_git(argv: Sequence[str]) -> str:
    """git in the flow's checkout; its remote already carries the flow's credentials."""
    done = subprocess.run(["git", *argv], capture_output=True, text=True, timeout=120, check=False)
    if done.returncode != 0:
        raise FlowGateError(f"git {argv[0]} failed ({done.returncode}): {done.stderr.strip()[:200]}")
    return done.stdout.strip()


def publish_proposal(git: Git, branch: str) -> str:
    """Commit turnike-flow/proposal.json on the MR branch and push it; returns the new sha."""
    git(["add", "--", str(PROPOSAL)])
    git(["commit", "-q", "-m", PROPOSAL_COMMIT, "--", str(PROPOSAL)])
    git(["push", "-q", "origin", f"HEAD:refs/heads/{branch}"])
    return git(["rev-parse", "HEAD"])


def _check_exit_record(record: Mapping[str, Any], api: Any, project: str, job_id: int | None, iid: int) -> None:
    """The CI record must be an available exit decision for this MR that gated exactly our proposal."""
    if record.get("stage") != "exit" or int(record.get("mr_iid", -1)) != iid or not record.get("gate_available"):
        raise FlowGateError("CI exit record is unavailable or for another MR/stage")
    gated = json.loads(api.get_bytes(f"projects/{project_path(project)}/jobs/{job_id}/artifacts/turnike/exit-proposal.json"))
    if gated != json.loads(PROPOSAL.read_text(encoding="utf-8")):
        raise FlowGateError("CI exit record gated a different proposal")


def _person_approved(api: Any, project: str, iid: int, sha: str, mr: Mapping[str, Any], record: Mapping[str, Any],
                     sleep: Sleep, started: float, stage: str = "exit") -> bool:
    """Opt-in (target policy approve.flow_wait_s): a person approved this ESCALATE through the manual approve job
    of the pipeline of `sha` (turnike-approve on the proposal commit at exit, turnike-approve-entry on the MR head
    at entry). An approval given before the flow was mentioned again is found on the first poll.

    Anything that cannot be read leaves the ESCALATE standing."""
    if not flow_approval.approvable(record):
        return False
    try:
        policy = load_policy(fetch_target_policy(api, project, mr["target_branch"], WORKDIR / "policy.yml"))
        budget = flow_approval.approval_budget(policy, _clock() - started)
        if budget <= 0:
            _log(f"{stage}: approval wait skipped (flow_wait_s {policy.approve.flow_wait_s}, no time left in the step)")
            return False
        proposal = json.loads(PROPOSAL.read_text(encoding="utf-8")) if stage == "exit" else None
        check = flow_approval.wait_for_approval(api, project, iid, sha, record, proposal, policy, sleep, budget, POLL_S,
                                                _clock, stage=stage)
    except Exception as exc:  # noqa: BLE001 - no readable approval, no approval: the ESCALATE stands
        _log(f"{stage}: approval not checked ({type(exc).__name__}: {str(exc)[:160]})")
        return False
    if check is None:
        _log(f"{stage}: approval not checked (no pipeline for {'the proposal commit' if stage == 'exit' else 'the MR head'})")
        return False
    flow_approval.save(check, WORKDIR, stage)
    _log(f"{stage}: approval {check.status} ({check.outcome}){': ' + check.reason if check.reason else ''}"[:300])
    return check.status == "approved"


def run_stage(stage: str, api: Any, env: Mapping[str, str], decider: Decider, git: Git, sleep: Sleep,
              mr_arg: int | None = None) -> str:
    """Run one gate stage end to end and return the decision word."""
    started = _clock()
    project = resolve_project(env)
    iid = mr_arg or resolve_mr_iid(env)
    if not project or not iid:
        raise FlowGateError("cannot resolve project id / MR iid from the flow environment")
    mr = api.get_json(f"projects/{project_path(project)}/merge_requests/{iid}")
    live = bool(env.get("TURNIKE_ENDPOINT"))
    MR_BRANCH.write_text(str(mr.get("source_branch", "")), encoding="utf-8")
    drop_state(f"{stage}.decision.json", WORKDIR)  # a stage that fails leaves no record to report
    drop_state(flow_approval.approval_file(stage), WORKDIR)
    if stage == "entry":
        write_state("entry.sha", str(mr.get("sha", "")), WORKDIR)
        MR_URL.write_text(str(mr.get("web_url", "")), encoding="utf-8")
    if stage == "exit":
        load_proposal(PROPOSAL)  # malformed or missing -> exception -> fail closed
    sha = ""
    if live:
        policy_path = fetch_target_policy(api, project, mr["target_branch"], WORKDIR / "policy.yml")
        record = decide_live(api, project, iid, stage, policy_path, env, decider, PROPOSAL if stage == "exit" else None)
    elif stage == "entry":
        record, _ = wait_for_ci_record(api, project, iid, str(mr.get("sha", "")), "entry", sleep)
    else:
        sha = publish_proposal(git, mr["source_branch"])
        remember_proposal(sha, WORKDIR)  # the verify step's anchor (gate/flow_verify.py)
        record, job_id = wait_for_ci_record(api, project, iid, sha, "exit", sleep)
        _check_exit_record(record, api, project, job_id, iid)
    write_state(f"{stage}.decision.json", json.dumps(record, indent=2), WORKDIR)
    decision = str(record.get("decision", FAIL_CLOSED)) if record.get("gate_available", True) else FAIL_CLOSED
    held_sha = sha if stage == "exit" else str(mr.get("sha", ""))  # the pipeline whose approve job a person plays
    if stage in flow_approval.STAGES and not live and decision == "ESCALATE" and \
            _person_approved(api, project, iid, held_sha, mr, record, sleep, started, stage):
        return "ALLOW"  # the record stays the gate's ESCALATE; <stage>.approval.json says who released it
    return decision if decision in DECISIONS else FAIL_CLOSED


def run_verify(api: Any, env: Mapping[str, str], sleep: Sleep, mr_arg: int | None = None,
               wait_s: float = VERIFY_WAIT_S, poll_s: float = POLL_S) -> str:
    """After the executor: route on the verify stage for the MR source branch head (gate/flow_verify.py).

    The trusted code recomputes the verdict and takes the stricter of it and the CI `turnike-verify`
    record. SKIP (go on to the summary as in 1.8.0) only when the target policy has no verify rules or the
    head is still the proposal commit this flow published; ESCALATE when anything cannot be checked."""
    project, iid = resolve_project(env), mr_arg or resolve_mr_iid(env)
    if not project or not iid:
        raise FlowGateError("cannot resolve project id / MR iid from the flow environment")
    proj = project_path(project)
    mr = api.get_json(f"projects/{proj}/merge_requests/{iid}")
    policy = load_policy(fetch_target_policy(api, project, mr["target_branch"], WORKDIR / "policy.yml"))
    branch = api.get_json(f"projects/{proj}/repository/branches/{quote(str(mr['source_branch']), safe='')}")
    head = str((branch.get("commit") or {}).get("id") or "")
    if not head:
        raise FlowGateError("cannot read the MR source branch head")
    return verify_head(api, project, iid, mr, head, policy, ci_record, sleep, WORKDIR, wait_s, poll_s)


def _write_approved(stage: str, decision: str) -> None:
    """On exit ALLOW: the gated plan plus the MR source branch (read by the gate from the API; the
    executor has no tool that can look it up and .git is excluded from its file tools). The workspace copy is
    the executor's instruction; the trusted copy is what the summary measures its commit against."""
    if stage == "exit" and decision == "ALLOW":
        plan = json.loads(PROPOSAL.read_text(encoding="utf-8"))
        branch = MR_BRANCH.read_text(encoding="utf-8").strip() if MR_BRANCH.exists() else ""
        approved = {**plan, "mr_source_branch": branch} if branch else plan
        write_state(APPROVED, json.dumps(approved, indent=2), WORKDIR)
    else:
        drop_state(APPROVED, WORKDIR)


def changes_outside_scope(api: Any, project: str, mr: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Paths changed since the entry gate (flow bookkeeping excluded), and those not in the approved plan.

    Both anchors come from the trusted state: an executor that rewrote turnike-flow/entry.sha to the head or widened
    turnike-flow/approved.json would otherwise hide its own paths from the note (2026-10-20, external audit)."""
    entry_sha = (read_trusted("entry.sha") or "").strip()
    if not entry_sha or entry_sha == mr.get("sha"):
        return [], []
    approved_text = read_trusted(APPROVED)
    approved = json.loads(approved_text) if approved_text else {"actions": []}
    allowed = {p for action in approved.get("actions", []) for p in action.get("paths", [])}
    compare = api.get_json(
        f"projects/{project_path(project)}/repository/compare",
        {"from": entry_sha, "to": mr.get("sha"), "straight": "true"},
    )
    touched = [p for p in dict.fromkeys(d.get("new_path") for d in compare.get("diffs") or [] if d.get("new_path"))
               if not p.startswith(f"{WORKDIR}/")]
    return touched, [p for p in touched if p not in allowed]


def _resolve_mr(env: Mapping[str, str], api: Any, mr_arg: int | None) -> tuple[str, int, dict[str, Any]]:
    """(project, iid, the MR as the API answers now)."""
    project, iid = resolve_project(env), mr_arg or resolve_mr_iid(env)
    if not project or not iid:
        raise FlowGateError("cannot resolve project id / MR iid from the flow environment")
    return project, iid, api.get_json(f"projects/{project_path(project)}/merge_requests/{iid}")


def _decision_line(stage: str) -> str:
    """One stage of the note, from the trusted record only; none means the stage left no record (not run)."""
    text = read_trusted(f"{stage}.decision.json")
    if text is None:
        return f"- {stage} gate: not run (no trusted record)"
    rec = json.loads(text)
    reasons = ", ".join(rec.get("reasons") or []) or "no rule fired"
    return (f"- {stage} gate: **{rec.get('decision')}** ({reasons}) · {rec.get('model')} · "
            f"{round(float(rec.get('latency_ms') or 0))} ms")


def summary_note(env: Mapping[str, str], api: Any, mr_arg: int | None = None) -> str:
    """The closing note (posted by the flow's create_merge_request_note step)."""
    project, iid, mr = _resolve_mr(env, api, mr_arg)
    return _summary_body(api, project, mr)


def _summary_body(api: Any, project: str, mr: Mapping[str, Any]) -> str:
    """Built from the trusted state and the API only: nothing under turnike-flow/ is read here, because the
    executor ran before this step and could have rewritten any of it (2026-10-20, external audit)."""
    lines = ["**Turnike summary**", "", *(_decision_line(stage) for stage in ("entry", "exit", "verify"))]
    lines = [*lines, *flow_approval.summary_lines(trusted_state())]
    touched, outside = changes_outside_scope(api, project, mr)
    if touched:
        lines = [*lines, f"- executor changed: {_code_paths(touched)}"]
    if outside:
        lines = [*lines, f"- :warning: outside the approved scope: {_code_paths(outside)}; "
                         "a person must review these before merging"]
    elif touched:
        lines = [*lines, "- every changed path is inside the plan the exit gate approved"]
    lines = [*lines, "", "Turnike decided both gates with its own model in CI (receipts above). "
                         "Merging and the production deploy stay with a person."]
    return guard_quick_actions("\n".join(lines))


def _code_paths(paths: Sequence[str]) -> str:
    """Paths the API named, which the MR chose: backticks neutralised and one line each, so a path cannot close the
    code span and start a line of its own in the note (a `/merge` quick action, an @mention; audit 2026-10-20)."""
    return ", ".join(f"`{inline_text(p)}`" for p in paths)


def remove_proposal(git: Git, branch: str) -> None:
    """Best effort: drop turnike-flow/proposal.json from the MR branch (it lives in the history)."""
    git(["fetch", "-q", "origin", f"refs/heads/{branch}"])
    git(["checkout", "-q", "-B", branch, "FETCH_HEAD"])
    if not PROPOSAL.exists():
        return
    git(["rm", "-q", "--", str(PROPOSAL)])
    git(["commit", "-q", "-m", CLEANUP_COMMIT])
    git(["push", "-q", "origin", f"HEAD:refs/heads/{branch}"])


def _remove_branch_proposal(stage: str, env: Mapping[str, str], api: Any, git: Git, mr_arg: int | None) -> None:
    """Best effort removal of the proposal file from the MR source branch; failures are only logged."""
    try:
        project, iid = resolve_project(env), mr_arg or resolve_mr_iid(env)
        mr = api.get_json(f"projects/{project_path(project)}/merge_requests/{iid}")
        remove_proposal(git, mr["source_branch"])
    except (FlowGateError, GitLabError, KeyError, OSError, subprocess.SubprocessError) as exc:
        _log(f"{stage}: proposal file not removed ({type(exc).__name__}: {str(exc)[:160]})")


def run_summary(env: Mapping[str, str], api: Any, git: Git, mr_arg: int | None) -> str:
    """Right before the flow's summary_target / summary_body steps read them: mr_url.txt from the MR the API
    answers now (never the workspace copy the executor could have pointed at another MR) and summary.md from the
    trusted state. Both were removed when this stage started, so a failure here posts nothing. No route file is
    read: the words that brought the flow here are the routers' business."""
    project, iid, mr = _resolve_mr(env, api, mr_arg)
    url = str(mr.get("web_url") or "")
    if not url:
        raise FlowGateError("the MR has no web_url: the summary note cannot be addressed")
    MR_URL.write_text(url, encoding="utf-8")
    SUMMARY.write_text(_summary_body(api, project, mr), encoding="utf-8")
    _remove_branch_proposal("summary", env, api, git, mr_arg)
    return "DONE"


def run_cleanup(env: Mapping[str, str], api: Any, git: Git, mr_arg: int | None) -> str:
    """Exit gate did not ALLOW: the proposal file must not stay on the MR branch (!5/!6 kept it). Reads no route."""
    _remove_branch_proposal("cleanup", env, api, git, mr_arg)
    return "DONE"


def _reset_outputs(stage: str, route: Path, gate_stage: bool) -> None:
    """First thing in every stage, before anything that can fail: this stage's route is the fail-closed word and
    the files a later deterministic step reads are gone until the stage writes them from trusted inputs.

    exit runs right before the executor, so it also removes verify.route: the executor's successor starts without
    a route, and one the executor plants is overwritten the moment the verify step starts (the one case left,
    a verify step that never starts, is written up in docs/APPROVE_LOOP_SPEC.md). summary removes mr_url.txt and
    summary.md, so a failed summary step never posts a planted note."""
    route.write_text(FAIL_CLOSED if gate_stage else "DONE", encoding="utf-8")
    if stage == "exit":
        (WORKDIR / "verify.route").unlink(missing_ok=True)
    if stage == "summary":
        MR_URL.unlink(missing_ok=True)
        SUMMARY.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None, api: Any = None, env: Mapping[str, str] | None = None,
         decider: Decider | None = None, git: Git | None = None, sleep: Sleep | None = None) -> int:
    """CLI entry. Always exits 0; the decision word goes to stdout and turnike-flow/<stage>.route."""
    parser = argparse.ArgumentParser(prog="gate.flow_gate")
    parser.add_argument("stage", choices=("entry", "exit", "summary", "cleanup", "verify"))
    parser.add_argument("--mr", type=int, default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    environ = dict(os.environ) if env is None else dict(env)
    WORKDIR.mkdir(parents=True, exist_ok=True)
    route = WORKDIR / f"{args.stage}.route"
    gate_stage = args.stage in ("entry", "exit", "verify")
    _reset_outputs(args.stage, route, gate_stage)
    # No client-level retry here: the flow's polls retry transient errors themselves under the step budget.
    client = api if api is not None else GitLabApi.from_env(environ, retries=1)
    captured = io.StringIO()
    try:
        with contextlib.redirect_stderr(captured), contextlib.redirect_stdout(captured):
            if args.stage == "summary":
                word = run_summary(environ, client, git or run_git, args.mr)
            elif args.stage == "cleanup":
                word = run_cleanup(environ, client, git or run_git, args.mr)
            elif args.stage == "verify":
                word = run_verify(client, environ, sleep or time.sleep, args.mr)
            else:
                word = run_stage(args.stage, client, environ, decider or gate_cli.main, git or run_git,
                                 sleep or time.sleep, args.mr)
    except Exception as exc:  # noqa: BLE001 - any failure must route to the fail-closed branch
        _log(f"{args.stage}: {type(exc).__name__}: {str(exc)[:300]}")
        word = FAIL_CLOSED if gate_stage else "DONE"
    if args.stage in ("entry", "exit"):
        _write_approved(args.stage, word)
    route.write_text(word, encoding="utf-8")
    if captured.getvalue():
        _log(captured.getvalue()[:2000])
    sys.stdout.write(word)
    if gate_stage and word != "ALLOW" and _RUN_LOG:
        # The flow routes on the .route file, never on stdout; these lines only make the session log readable:
        # why the stage held (no CI record, approval void / skipped, exception), bounded.
        sys.stdout.write("".join(f"\nturnike: {line[:300]}" for line in _RUN_LOG[-RUN_LOG_LINES:]))
    sys.stdout.flush()
    return 0


_RUN_LOG: list[str] = []  # this process's log lines; printed after a non-ALLOW word (the session log shows stdout)
RUN_LOG_LINES = 12


def _log(message: str) -> None:
    _RUN_LOG.append(message)
    try:
        WORKDIR.mkdir(parents=True, exist_ok=True)
        with (WORKDIR / "flow_gate.log").open("a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main())
