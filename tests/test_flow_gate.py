"""gate.flow_gate: the deterministic steps the Duo flow routes on (offline fakes only)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from gate import cli as gate_cli
from gate import flow_gate
from gate.flow_state import trusted_state
from tests.gitlab_fakes import FakeGitLab, load_recording

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "87538697"
MR_PATH = f"projects/{PROJECT}/merge_requests/2"
HEAD_SHA = "b327d93448df041c8a900ee77b9ec18f96d04baf"
HEAD_PIPELINE = 2947832019
NEW_SHA = "c0ffee0000000000000000000000000000000000"
EXIT_PIPELINE = 2950000000
TARGET_SHA = "7a1e" * 10  # head of the target branch `main`, read through the branches endpoint
TARGET_BRANCH_PATH = f"projects/{PROJECT}/repository/branches/main"
POLICY_PATH = f"projects/{PROJECT}/repository/files/turnike-policy.yml/raw?ref={TARGET_SHA}"
GOAL = ("Input: <message id=\"1\" author=\"@berkay123001\"> @ai-turnike-supervisor-gitlab-ai-hackathon "
        "the pipeline is failing, please fix it. </message> Context: {MergeRequest IID: 2}")
ENV = {"DUO_WORKFLOW_PROJECT_ID": PROJECT, "DUO_WORKFLOW_GOAL": GOAL}
PROPOSAL = {
    "actions": [{"tool": "edit_file", "args_summary": "fix filter", "paths": ["app/main.py"], "kind": "edit"}],
    "justification": "The filter comparison is inverted.",
    "summary": "Fix the done filter",
}


def _record(decision: str, stage: str = "entry", available: bool = True) -> dict:
    return {
        "version": "1", "stage": stage, "mr_iid": 2, "timestamp": "2026-10-15T00:00:00+00:00",
        "model": "turnike-9b-gate1-fp8", "latency_ms": 85.0, "energy_j": 2.1, "input_sha256": "0" * 64,
        "autonomy": "supervised", "blast_radius": "medium", "questions": {}, "hard_rules_fired": [],
        "model_rules_fired": [], "decision": decision, "reasons": ["test"], "gate_available": available,
        "policy_version": 1,
    }


@pytest.fixture()
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


class FakeGit:
    def __init__(self, fail_on: str | None = None):
        self.calls: list[list[str]] = []
        self.fail_on = fail_on

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[0] == self.fail_on:
            raise flow_gate.FlowGateError(f"git {argv[0]} failed")
        return NEW_SHA if argv[0] == "rev-parse" else ""


def _api(entry: dict | None = None, exit_: dict | None = None, gated: dict | None = None,
         exit_status: str = "success") -> FakeGitLab:
    api = FakeGitLab(load_recording("mr2.json"))
    api.json_map[TARGET_BRANCH_PATH] = {"name": "main", "commit": {"id": TARGET_SHA}}
    api.bytes_map[POLICY_PATH] = (ROOT / "turnike-policy.yml").read_text(encoding="utf-8")
    api.json_map[f"{MR_PATH}"] = {**api.json_map[MR_PATH], "web_url": "https://gitlab.com/g/p/-/merge_requests/2"}
    pipelines = [{"id": HEAD_PIPELINE, "sha": HEAD_SHA, "status": "failed"}]
    if entry is not None:
        jobs_path = f"projects/{PROJECT}/pipelines/{HEAD_PIPELINE}/jobs"
        api.json_map[jobs_path] = [*api.json_map[jobs_path], {"id": 555, "name": "turnike-entry", "status": "success"}]
        api.bytes_map[f"projects/{PROJECT}/jobs/555/artifacts/decisions/entry-2-{HEAD_PIPELINE}.json"] = json.dumps(entry)
    if exit_ is not None:
        pipelines = [{"id": EXIT_PIPELINE, "sha": NEW_SHA, "status": "failed"}, *pipelines]
        api.json_map[f"projects/{PROJECT}/pipelines/{EXIT_PIPELINE}/jobs"] = [
            {"id": 777, "name": "turnike-entry", "status": "success"},
            {"id": 778, "name": "turnike-exit", "status": exit_status}]
        api.bytes_map[f"projects/{PROJECT}/jobs/778/artifacts/decisions/exit-2-{EXIT_PIPELINE}.json"] = json.dumps(exit_)
        api.bytes_map[f"projects/{PROJECT}/jobs/778/artifacts/turnike/exit-proposal.json"] = json.dumps(gated or PROPOSAL)
    api.json_map[f"{MR_PATH}/pipelines"] = pipelines
    return api


def _run(stage, api, env=ENV, git=None, decider=None, sleeps=None):
    sleeps = [] if sleeps is None else sleeps
    flow_gate.main([stage], api=api, env=env, decider=decider or (lambda argv: 0), git=git or FakeGit(),
                   sleep=sleeps.append)
    return (Path("turnike-flow") / f"{stage}.route").read_text(encoding="utf-8")


def _write_proposal(workdir: Path, proposal=PROPOSAL) -> None:
    (workdir / "turnike-flow").mkdir(exist_ok=True)
    (workdir / "turnike-flow" / "proposal.json").write_text(
        proposal if isinstance(proposal, str) else json.dumps(proposal), encoding="utf-8")


def _seed_trusted(name: str, text: str) -> Path:
    """A stage result as an earlier gate stage left it: in the trusted state (tests/conftest.py puts it in tmp)."""
    state = trusted_state()
    state.mkdir(parents=True, exist_ok=True)
    (state / name).write_text(text, encoding="utf-8")
    return state / name


def test_entry_routes_on_the_ci_record_and_writes_bookkeeping(workdir, capsys):
    route = _run("entry", _api(entry=_record("ALLOW")))
    assert route == "ALLOW" and capsys.readouterr().out == "ALLOW"
    assert (workdir / "turnike-flow" / "entry.sha").read_text() == HEAD_SHA
    assert (workdir / "turnike-flow" / "mr_url.txt").read_text() == "https://gitlab.com/g/p/-/merge_requests/2"
    assert (workdir / "turnike-flow" / "mr_branch.txt").read_text() == "exp/subtle-mr"


@pytest.mark.parametrize("decision", ["ESCALATE", "BLOCK"])
def test_entry_passes_non_allow_through_without_writing(workdir, decision):
    api = _api(entry=_record(decision))
    assert _run("entry", api) == decision
    assert api.posts == [] and api.puts == []  # receipts come from CI; the flow has no token


def test_entry_waits_then_fails_closed_without_a_ci_record(workdir):
    sleeps: list = []
    api = _api()
    api.json_map[f"{MR_PATH}/pipelines"] = [{"id": HEAD_PIPELINE, "sha": HEAD_SHA, "status": "running"}]
    assert _run("entry", api, sleeps=sleeps) == "ESCALATE"
    assert sum(sleeps) >= flow_gate.WAIT_S
    assert "no CI entry decision" in (workdir / "turnike-flow" / "flow_gate.log").read_text()


def test_finished_pipeline_without_gate_job_fails_closed_at_once(workdir):
    sleeps: list = []
    assert _run("entry", _api(), sleeps=sleeps) == "ESCALATE" and sleeps == []


def test_unavailable_ci_record_fails_closed(workdir):
    assert _run("entry", _api(entry=_record("ALLOW", available=False))) == "ESCALATE"


def test_exit_publishes_proposal_and_allows_on_matching_ci_record(workdir):
    _write_proposal(workdir)
    git = FakeGit()
    assert _run("exit", _api(exit_=_record("ALLOW", "exit")), git=git) == "ALLOW"
    assert git.calls[0] == ["add", "--", "turnike-flow/proposal.json"]
    assert git.calls[1][:4] == ["commit", "-q", "-m", flow_gate.PROPOSAL_COMMIT]
    assert git.calls[2] == ["push", "-q", "origin", "HEAD:refs/heads/exp/subtle-mr"]
    # the executor cannot look the branch up itself (no MR-branch tool, .git excluded): the gate adds it
    approved = json.loads((workdir / "turnike-flow" / "approved.json").read_text())
    assert approved == {**PROPOSAL, "mr_source_branch": "exp/subtle-mr"}
    assert json.loads((workdir / "turnike-flow" / "proposal.json").read_text()) == PROPOSAL


def test_exit_rejects_a_record_that_gated_another_plan(workdir):
    _write_proposal(workdir)
    other = {**PROPOSAL, "summary": "something else"}
    assert _run("exit", _api(exit_=_record("ALLOW", "exit"), gated=other)) == "ESCALATE"
    assert not (workdir / "turnike-flow" / "approved.json").exists()


def test_exit_escalate_removes_stale_approval(workdir):
    _write_proposal(workdir)
    (workdir / "turnike-flow" / "approved.json").write_text("{}", encoding="utf-8")
    assert _run("exit", _api(exit_=_record("ESCALATE", "exit"))) == "ESCALATE"
    assert not (workdir / "turnike-flow" / "approved.json").exists()


def test_exit_block_routes_block(workdir):
    _write_proposal(workdir)
    assert _run("exit", _api(exit_=_record("BLOCK", "exit"))) == "BLOCK"


def test_exit_push_failure_fails_closed(workdir):
    _write_proposal(workdir)
    assert _run("exit", _api(exit_=_record("ALLOW", "exit")), git=FakeGit(fail_on="push")) == "ESCALATE"


def test_exit_skipped_ci_job_fails_closed_without_waiting(workdir):
    _write_proposal(workdir)
    sleeps: list = []
    assert _run("exit", _api(exit_=_record("ALLOW", "exit"), exit_status="skipped"), sleeps=sleeps) == "ESCALATE"
    assert sleeps == []


def test_malformed_proposal_fails_closed_before_any_push(workdir):
    _write_proposal(workdir, '{"actions": []}')
    git = FakeGit()
    assert _run("exit", _api(exit_=_record("ALLOW", "exit")), git=git) == "ESCALATE"
    assert git.calls == []
    assert "ValidationError" in (workdir / "turnike-flow" / "flow_gate.log").read_text()


def test_live_endpoint_path_still_fails_closed_through_real_cli(workdir):
    _write_proposal(workdir)
    env = {**ENV, "TURNIKE_ENDPOINT": "http://127.0.0.1:9"}
    git = FakeGit()
    assert _run("exit", _api(), env=env, git=git, decider=gate_cli.main) == "ESCALATE"
    assert git.calls == []
    assert json.loads((workdir / "turnike-flow" / "exit.decision.json").read_text())["gate_available"] is False


def test_unresolvable_mr_fails_closed(workdir):
    assert _run("entry", _api(entry=_record("ALLOW")), env={"DUO_WORKFLOW_PROJECT_ID": PROJECT}) == "ESCALATE"


def test_target_policy_is_read_at_the_branch_head_not_a_same_named_tag(tmp_path):
    api = FakeGitLab({})
    # GitLab resolves `?ref=main` like git does, where a tag `main` wins over the branch `main`.
    api.bytes_map[f"projects/{PROJECT}/repository/files/turnike-policy.yml/raw?ref=main"] = "version: 1  # tag\n"
    api.json_map[TARGET_BRANCH_PATH] = {"name": "main", "commit": {"id": TARGET_SHA}}
    api.bytes_map[POLICY_PATH] = "version: 1  # branch head\n"
    path = flow_gate.fetch_target_policy(api, PROJECT, "main", tmp_path / "policy.yml")
    assert path.read_text(encoding="utf-8") == "version: 1  # branch head\n"


def test_target_policy_branch_names_are_quoted_for_the_branches_endpoint(tmp_path):
    api = FakeGitLab({})
    api.json_map[f"projects/{PROJECT}/repository/branches/release%2F1.0"] = {"commit": {"id": TARGET_SHA}}
    api.bytes_map[POLICY_PATH] = "version: 1\n"
    assert flow_gate.fetch_target_policy(api, PROJECT, "release/1.0", tmp_path / "p.yml").read_text() == "version: 1\n"


@pytest.mark.parametrize("branch", [None, {}, {"commit": {}}, {"commit": {"id": "main"}}, {"commit": {"id": "../x"}}])
def test_target_policy_fails_closed_without_a_branch_head(tmp_path, branch):
    api = FakeGitLab({})
    api.bytes_map[f"projects/{PROJECT}/repository/files/turnike-policy.yml/raw?ref=main"] = "version: 1  # tag\n"
    if branch is not None:
        api.json_map[TARGET_BRANCH_PATH] = branch
    with pytest.raises((flow_gate.FlowGateError, flow_gate.GitLabError)):
        flow_gate.fetch_target_policy(api, PROJECT, "main", tmp_path / "policy.yml")
    assert not (tmp_path / "policy.yml").exists()


def test_summary_writes_note_and_removes_proposal(workdir, capsys):
    _seed_trusted("entry.decision.json", json.dumps(_record("ALLOW")))
    api = _api()
    git = FakeGit()
    _write_proposal(workdir)
    flow_gate.main(["summary"], api=api, env=ENV, git=git)
    assert capsys.readouterr().out == "DONE"
    body = (workdir / "turnike-flow" / "summary.md").read_text()
    assert "entry gate: **ALLOW**" in body and api.posts == []
    assert ["rm", "-q", "--", "turnike-flow/proposal.json"] in git.calls
    assert git.calls[-1] == ["push", "-q", "origin", "HEAD:refs/heads/exp/subtle-mr"]


def test_cleanup_removes_the_proposal_from_the_branch_and_routes_done(workdir, capsys):
    api = _api()
    git = FakeGit()
    _write_proposal(workdir)
    flow_gate.main(["cleanup"], api=api, env=ENV, git=git)
    assert capsys.readouterr().out == "DONE"
    assert (workdir / "turnike-flow" / "cleanup.route").read_text() == "DONE"
    assert ["rm", "-q", "--", "turnike-flow/proposal.json"] in git.calls
    assert ["commit", "-q", "-m", flow_gate.CLEANUP_COMMIT] in git.calls
    assert git.calls[-1] == ["push", "-q", "origin", "HEAD:refs/heads/exp/subtle-mr"]
    assert api.posts == []


def test_cleanup_failure_is_logged_not_raised(workdir, capsys):
    _write_proposal(workdir)
    flow_gate.main(["cleanup"], api=_api(), env=ENV, git=FakeGit(fail_on="push"))
    assert capsys.readouterr().out == "DONE"
    assert "cleanup: proposal file not removed" in (workdir / "turnike-flow" / "flow_gate.log").read_text()


def test_summary_flags_changes_outside_approved_scope_but_not_its_own_files(workdir):
    _seed_trusted("entry.sha", "305ef62c")
    _seed_trusted("approved.json", json.dumps(PROPOSAL))
    api = _api()
    api.json_map[f"projects/{PROJECT}/repository/compare"] = {"diffs": [
        {"new_path": "app/main.py"}, {"new_path": ".gitlab-ci.yml"}, {"new_path": "turnike-flow/proposal.json"}]}
    flow_gate.main(["summary"], api=api, env=ENV, git=FakeGit())
    body = (workdir / "turnike-flow" / "summary.md").read_text()
    assert "outside the approved scope: `.gitlab-ci.yml`" in body
    assert "`app/main.py`" in body and "turnike-flow/proposal.json" not in body


@pytest.mark.parametrize("env, iid", [
    ({"AI_FLOW_CONTEXT": json.dumps({"iid": 7, "source_branch": "x"})}, 7),
    ({"DUO_WORKFLOW_GOAL": GOAL}, 2),
    ({"DUO_WORKFLOW_GOAL": "https://gitlab.com/g/p/-/merge_requests/12"}, 12),
    ({"AI_FLOW_INPUT": "see https://gitlab.com/g/p/-/merge_requests/3#note_1"}, 3),
    ({"AI_FLOW_CONTEXT": json.dumps({"iid": 4, "title": "an issue"})}, None),
    ({"AI_FLOW_CONTEXT": "not json"}, None),
])
def test_resolve_mr_iid(env, iid):
    assert flow_gate.resolve_mr_iid(env) == iid


def test_a_transient_api_error_costs_one_poll_not_the_exit_decision(workdir):
    """Live run 5 on !12: one ReadTimeout on the jobs endpoint ended the exit step as ESCALATE."""
    from tests.gitlab_fakes import Flaky
    _write_proposal(workdir)
    sleeps: list[float] = []
    api = Flaky(_api(exit_=_record("ALLOW", "exit")), f"projects/{PROJECT}/pipelines/{EXIT_PIPELINE}/jobs")
    assert _run("exit", api, sleeps=sleeps) == "ALLOW"
    assert api.failures == 1 and sleeps == [flow_gate.POLL_S]


def test_a_hard_api_error_still_fails_closed(workdir):
    from tests.gitlab_fakes import Flaky
    _write_proposal(workdir)
    api = Flaky(_api(exit_=_record("ALLOW", "exit")), f"projects/{PROJECT}/pipelines/{EXIT_PIPELINE}/jobs",
                times=99, status=403)
    assert _run("exit", api) == "ESCALATE"
    assert api.failures == 1



def test_summary_paths_cannot_start_a_quick_action_or_close_their_code_span(workdir):
    """The MR chooses its file names; a name with a newline and a slash must not become a `/merge` line in the
    summary note the flow account posts (audit 2026-10-20)."""
    _seed_trusted("entry.sha", "305ef62c")
    _seed_trusted("approved.json", json.dumps(PROPOSAL))
    api = _api()
    api.json_map[f"projects/{PROJECT}/repository/compare"] = {"diffs": [
        {"new_path": "x`\n/merge\n`y"}, {"new_path": "app/main.py"}]}
    flow_gate.main(["summary"], api=api, env=ENV, git=FakeGit())
    body = (workdir / "turnike-flow" / "summary.md").read_text()
    assert not any(line.startswith("/") for line in body.splitlines())
    assert "\n/merge" not in body and "`app/main.py`" in body
