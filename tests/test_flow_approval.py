"""gate/flow_approval.py + gate.flow_gate exit: the opt-in wait for a person's approval of an exit ESCALATE."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from gate import approval, flow_approval, flow_gate
from gate.approval_schema import ApprovalCheck, Approver
from gate.policy import load_policy
from gate.schema import DecisionRecord
from tests.gitlab_fakes import deployment, deployments_path
from tests.test_flow_gate import (  # noqa: F401 - workdir is a fixture
    ENV, EXIT_PIPELINE, NEW_SHA, POLICY_PATH, PROJECT, PROPOSAL, ROOT, FakeGit, _api, _record, _run, _write_proposal,
    workdir,
)

APPROVE_JOB = 779
USER = {"id": 101, "username": "berkay", "bot": False}
WAIT = 60
APPROVAL_PATH = f"projects/{PROJECT}/jobs/{APPROVE_JOB}/artifacts/decisions/approve-2-{EXIT_PIPELINE}.json"


def _policy_text(wait: int = WAIT) -> str:
    return (ROOT / "turnike-policy.yml").read_text(encoding="utf-8") + f"\napprove:\n  flow_wait_s: {wait}\n"


def _approval_json(tmp_path: Path, wait: int = WAIT) -> str:
    (tmp_path / "policy.yml").write_text(_policy_text(wait), encoding="utf-8")
    inp = approval.ApprovalInput(
        mr_iid=2, pipeline=EXIT_PIPELINE, job_id=APPROVE_JOB, commit=NEW_SHA,
        approver=Approver(username="berkay", id=101, access_level=40),
        record=DecisionRecord.model_validate(_record("ESCALATE", "exit")), record_name="decisions/exit.json",
        proposal=PROPOSAL, policy=load_policy(tmp_path / "policy.yml"), environment="turnike-approval")
    return approval.decide_approval(inp, "2026-10-15T00:03:00+00:00").model_dump_json()


def _escalated(tmp_path: Path, status: str | None = "success", wait: int = WAIT, decision: str = "ESCALATE"):
    api = _api(exit_=_record(decision, "exit"))
    api.bytes_map[POLICY_PATH] = _policy_text(wait)
    if status is not None:
        jobs = f"projects/{PROJECT}/pipelines/{EXIT_PIPELINE}/jobs"
        approve_job = {"id": APPROVE_JOB, "name": "turnike-approve", "status": status, "user": dict(USER)}
        api.json_map[jobs] = [*api.json_map[jobs], approve_job]
        api.json_map[deployments_path(PROJECT)] = [deployment(approve_job)]  # it ran as the protected environment's deployment
        api.bytes_map[APPROVAL_PATH] = _approval_json(tmp_path, wait)
    api.json_map[f"projects/{PROJECT}/members/all/101"] = {"__error__": 401}  # the flow reads anonymously
    return api


def _flow_file(name: str) -> Path:
    return Path("turnike-flow") / name


def test_a_held_step_resumes_when_a_maintainer_approves(workdir, tmp_path) -> None:
    _write_proposal(workdir)
    sleeps: list[float] = []
    assert _run("exit", _escalated(tmp_path), sleeps=sleeps) == "ALLOW"
    assert sleeps == []  # the approval was already there at the first look
    assert json.loads(_flow_file("exit.decision.json").read_text())["decision"] == "ESCALATE"  # record unchanged
    check = ApprovalCheck.model_validate_json(_flow_file("exit.approval.json").read_text())
    assert check.status == "approved" and check.approver == "berkay" and check.access_level is None
    assert json.loads(_flow_file("approved.json").read_text())["actions"] == PROPOSAL["actions"]


def test_a_held_step_prints_why_after_the_word(workdir, tmp_path, capsys) -> None:
    """The flow routes on the .route file; stdout (shown in the session log) adds why the step held."""
    _write_proposal(workdir)
    assert _run("exit", _escalated(tmp_path, status="manual"), sleeps=[]) == "ESCALATE"
    out = capsys.readouterr().out
    assert out.startswith("ESCALATE\nturnike: ")
    assert "exit: approval skipped (skipped_not_run)" in out
    assert (Path("turnike-flow") / "exit.route").read_text(encoding="utf-8") == "ESCALATE"


def test_nobody_approves_within_the_wait(workdir, tmp_path) -> None:
    _write_proposal(workdir)
    sleeps: list[float] = []
    assert _run("exit", _escalated(tmp_path, status="manual"), sleeps=sleeps) == "ESCALATE"
    assert sum(sleeps) == WAIT and not _flow_file("approved.json").exists()
    check = ApprovalCheck.model_validate_json(_flow_file("exit.approval.json").read_text())
    assert check.status == "skipped" and check.outcome == "skipped_not_run"


def test_no_approve_job_ends_the_wait_at_once(workdir, tmp_path) -> None:
    _write_proposal(workdir)
    sleeps: list[float] = []
    assert _run("exit", _escalated(tmp_path, status=None), sleeps=sleeps) == "ESCALATE" and sleeps == []


def test_the_wait_is_off_when_the_policy_says_zero(workdir, tmp_path) -> None:
    _write_proposal(workdir)
    sleeps: list[float] = []
    assert _run("exit", _escalated(tmp_path, wait=0), sleeps=sleeps) == "ESCALATE"
    assert sleeps == [] and not _flow_file("exit.approval.json").exists()
    # The repo policy turns the wait on (owner decision 2026-10-18, 300 s); the library default stays 0.
    assert load_policy(ROOT / "turnike-policy.yml").approve.flow_wait_s == 300
    assert type(load_policy(ROOT / "turnike-policy.yml").approve)().flow_wait_s == 0


def test_a_block_is_never_waited_on(workdir, tmp_path) -> None:
    _write_proposal(workdir)
    assert _run("exit", _escalated(tmp_path, decision="BLOCK")) == "BLOCK"
    assert not _flow_file("exit.approval.json").exists()


def test_an_unreadable_policy_leaves_the_escalate(workdir, tmp_path) -> None:
    _write_proposal(workdir)
    api = _escalated(tmp_path)
    api.bytes_map[POLICY_PATH] = "approve: [not, a, mapping"
    assert _run("exit", api) == "ESCALATE" and not _flow_file("approved.json").exists()
    assert "approval not checked" in _flow_file("flow_gate.log").read_text()


def test_a_stale_approval_file_is_removed(workdir, tmp_path) -> None:
    _write_proposal(workdir)
    _flow_file("exit.approval.json").write_text("{}", encoding="utf-8")
    assert _run("exit", _escalated(tmp_path, wait=0)) == "ESCALATE"
    assert not _flow_file("exit.approval.json").exists()


def test_the_wait_never_runs_past_the_step_timeout(workdir, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_proposal(workdir)
    ticks = [0.0, flow_approval.EXIT_STEP_S - 20.0]  # stage start, then 20 s before the step's limit
    monkeypatch.setattr(flow_gate, "_clock", lambda: ticks.pop(0) if len(ticks) > 1 else ticks[0])
    sleeps: list[float] = []
    assert _run("exit", _escalated(tmp_path, status="manual"), sleeps=sleeps) == "ESCALATE"
    assert sleeps == [15.0]  # 20 s left: one poll interval, never the policy's 60 s


def test_budget_and_approvable_helpers() -> None:
    waiting = load_policy(ROOT / "turnike-policy.yml").model_copy(update={})  # repo policy: flow_wait_s 300
    off = waiting.model_copy(update={"approve": waiting.approve.model_copy(update={"flow_wait_s": 0})})
    assert waiting.approve.flow_wait_s == 300
    assert flow_approval.approval_budget(off, 0.0) == 0.0
    assert flow_approval.approval_budget(waiting, 100.0) == 300.0
    assert flow_approval.approval_budget(waiting, 400.0) == flow_approval.EXIT_STEP_S - 400.0
    assert flow_approval.approval_budget(waiting, 999.0) == 0.0
    assert flow_approval.approvable(_record("ESCALATE", "exit"))
    assert not flow_approval.approvable(_record("ESCALATE", "exit", available=False))
    assert not flow_approval.approvable(_record("ALLOW", "exit")) and not flow_approval.approvable({"stage": "x"})


def test_summary_names_the_approval_without_pinging(workdir) -> None:
    (workdir / "turnike-flow").mkdir()
    assert flow_approval.summary_line(workdir / "turnike-flow") is None
    check = ApprovalCheck(status="approved", outcome="approved", approver="berkay", access_level=40,
                          approved_at="2026-10-15T00:03:00+00:00", receipt_id="A0000", approves="X0000")
    flow_approval.save(check, workdir / "turnike-flow")
    line = flow_approval.summary_line(workdir / "turnike-flow")
    assert line == "- person approval of the exit ESCALATE: approved by @​berkay (Maintainer) at " \
                   "2026-10-15 00:03 UTC · receipt A0000 for X0000"
    (workdir / "turnike-flow" / "exit.approval.json").write_text("{", encoding="utf-8")
    assert flow_approval.summary_line(workdir / "turnike-flow") is None


def test_the_flow_summary_lists_the_approval(workdir, tmp_path) -> None:
    _write_proposal(workdir)
    assert _run("exit", _escalated(tmp_path)) == "ALLOW"
    flow_gate.main(["summary"], api=_api(), env=ENV, git=FakeGit())
    body = _flow_file("summary.md").read_text(encoding="utf-8")
    assert "exit gate: **ESCALATE**" in body
    assert "- person approval of the exit ESCALATE: approved by @​berkay (access level not read)" in body


def test_slow_api_calls_cannot_stretch_the_wait(workdir, tmp_path) -> None:
    api = _escalated(tmp_path, status="manual")
    now = [0.0]

    def clock() -> float:
        now[0] += 25.0  # every look at the clock: another slow API round trip
        return now[0]

    policy = load_policy(ROOT / "turnike-policy.yml")
    sleeps: list[float] = []
    _write_proposal(workdir)
    check = flow_approval.wait_for_approval(api, PROJECT, 2, NEW_SHA, _record("ESCALATE", "exit"), PROPOSAL, policy,
                                            sleeps.append, 60.0, 15.0, clock)
    assert check is not None and check.status == "skipped" and len(sleeps) <= 1


def test_a_transient_api_error_during_the_approval_wait_costs_one_poll(workdir, tmp_path) -> None:
    from tests.gitlab_fakes import Flaky
    _write_proposal(workdir)
    sleeps: list[float] = []
    inner = _escalated(tmp_path)
    jobs = f"projects/{PROJECT}/pipelines/{EXIT_PIPELINE}/jobs"
    api = Flaky(inner, jobs, times=2)  # the CI-record poll reads jobs first; the second failure hits the approval poll
    assert _run("exit", api, sleeps=sleeps) == "ALLOW"
    assert api.failures == 2 and sleeps == [flow_gate.POLL_S, flow_gate.POLL_S]

