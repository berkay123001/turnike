"""The trusted state outside the workspace (gate/flow_state.py), external audit 2026-10-20, findings 6 and 7.

The executor step runs between exit and verify with edit_file in the workspace, so everything under turnike-flow/
is its to rewrite. The summary note must come from copies it cannot reach, mr_url.txt from the API, and the route
of its successor must not be its to plant.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from gate import flow_gate, flow_state
from gate.approval_schema import ApprovalCheck
from tests.test_flow_approval import _escalated
from tests.test_flow_gate import (  # noqa: F401 - workdir is a fixture
    ENV, HEAD_SHA, MR_PATH, PROJECT, PROPOSAL, FakeGit, _api, _record, _run, _seed_trusted, _write_proposal, workdir,
)

FLOW = Path("turnike-flow")
FORGED = ApprovalCheck(status="approved", outcome="approved", approver="mallory", access_level=40,
                       approved_at="2026-10-15T00:03:00+00:00", receipt_id="A0000", approves="X0000")


def _summary(api=None) -> str:
    flow_gate.main(["summary"], api=api or _api(), env=ENV, git=FakeGit())
    return (FLOW / "summary.md").read_text(encoding="utf-8")


def test_trusted_state_is_outside_the_workspace_and_overridable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(flow_state.ROOT_ENV)
    assert flow_state.trusted_state() == Path("/tmp/turnike-trusted/state")
    monkeypatch.setenv(flow_state.ROOT_ENV, "/elsewhere")
    assert flow_state.trusted_state() == Path("/elsewhere/state")
    monkeypatch.setenv(flow_state.STATE_ENV, "/only/the/state")
    assert flow_state.trusted_state() == Path("/only/the/state")


def test_write_drop_and_read_touch_both_copies_but_believe_only_the_trusted_one(workdir: Path) -> None:
    flow_state.write_state("x.json", "{}", FLOW)
    assert (FLOW / "x.json").read_text() == "{}" and flow_state.read_trusted("x.json") == "{}"
    (FLOW / "x.json").write_text("forged")
    assert flow_state.read_trusted("x.json") == "{}"
    flow_state.drop_state("x.json", FLOW)
    assert not (FLOW / "x.json").exists() and flow_state.read_trusted("x.json") is None


def test_every_gate_stage_leaves_its_record_in_the_trusted_state(workdir: Path) -> None:
    assert _run("entry", _api(entry=_record("ALLOW"))) == "ALLOW"
    assert json.loads(flow_state.read_trusted("entry.decision.json"))["decision"] == "ALLOW"
    assert flow_state.read_trusted("entry.sha") == HEAD_SHA
    _write_proposal(workdir)
    assert _run("exit", _api(exit_=_record("ALLOW", "exit"))) == "ALLOW"
    assert json.loads(flow_state.read_trusted("exit.decision.json"))["stage"] == "exit"
    assert json.loads(flow_state.read_trusted("approved.json"))["actions"] == PROPOSAL["actions"]
    assert json.loads((FLOW / "approved.json").read_text()) == json.loads(flow_state.read_trusted("approved.json"))


def test_an_executor_rewritten_exit_record_does_not_change_the_summary(workdir: Path) -> None:
    """(a) The workspace copy is the executor's to rewrite; the note reads the trusted copy."""
    _write_proposal(workdir)
    assert _run("exit", _api(exit_=_record("ALLOW", "exit"))) == "ALLOW"
    forged = {**_record("BLOCK", "exit"), "reasons": ["invented by the executor"], "model": "nobody"}
    (FLOW / "exit.decision.json").write_text(json.dumps(forged), encoding="utf-8")
    body = _summary()
    assert "- exit gate: **ALLOW** (test) · turnike-9b-gate1-fp8" in body
    assert "invented" not in body and "BLOCK" not in body and "nobody" not in body


@pytest.mark.parametrize("stage", ["entry", "exit"])
def test_a_forged_approval_file_in_the_workspace_is_ignored(workdir: Path, stage: str) -> None:
    """(b) Nobody approved anything in this run; a well-formed approval file planted in the workspace names no one."""
    _seed_trusted(f"{stage}.decision.json", json.dumps(_record("ALLOW", stage)))
    FLOW.mkdir(exist_ok=True)
    (FLOW / f"{stage}.approval.json").write_text(FORGED.model_dump_json(indent=2), encoding="utf-8")
    body = _summary()
    assert "person approval" not in body and "mallory" not in body


def test_a_forged_approval_file_does_not_replace_the_real_approver(workdir: Path, tmp_path: Path) -> None:
    """The real approval (berkay, re-checked through the API) is in the trusted state; the workspace copy is not read."""
    _write_proposal(workdir)
    assert _run("exit", _escalated(tmp_path)) == "ALLOW"
    assert ApprovalCheck.model_validate_json(flow_state.read_trusted("exit.approval.json")).approver == "berkay"
    (FLOW / "exit.approval.json").write_text(FORGED.model_dump_json(indent=2), encoding="utf-8")
    body = _summary()
    assert "approved by @​berkay" in body and "mallory" not in body


def test_mr_url_is_rewritten_from_the_api_at_summary(workdir: Path) -> None:
    """(c) The executor pointed mr_url.txt at another MR; the summary step writes the MR the API answers."""
    FLOW.mkdir(exist_ok=True)
    (FLOW / "mr_url.txt").write_text("https://gitlab.com/evil/other/-/merge_requests/999", encoding="utf-8")
    _summary()
    assert (FLOW / "mr_url.txt").read_text(encoding="utf-8") == "https://gitlab.com/g/p/-/merge_requests/2"


def test_a_missing_trusted_decision_renders_as_not_run(workdir: Path) -> None:
    """(d) A record only the workspace holds was never written by a gate stage of this run."""
    FLOW.mkdir(exist_ok=True)
    (FLOW / "entry.decision.json").write_text(json.dumps(_record("ALLOW")), encoding="utf-8")
    body = _summary()
    assert "- entry gate: not run (no trusted record)" in body
    assert "- exit gate: not run (no trusted record)" in body
    assert "- verify gate: not run (no trusted record)" in body
    assert "**ALLOW**" not in body


def test_summary_anchors_executor_changes_on_the_trusted_entry_sha_and_plan(workdir: Path) -> None:
    """An executor that sets entry.sha to the head and widens approved.json would hide its own paths from the note."""
    _seed_trusted("entry.sha", "305ef62c")
    _seed_trusted("approved.json", json.dumps(PROPOSAL))
    FLOW.mkdir(exist_ok=True)
    (FLOW / "entry.sha").write_text(HEAD_SHA, encoding="utf-8")  # "nothing changed since entry"
    widened = {"actions": [{**PROPOSAL["actions"][0], "paths": ["app/main.py", ".gitlab-ci.yml"]}]}
    (FLOW / "approved.json").write_text(json.dumps(widened), encoding="utf-8")
    api = _api()
    api.json_map[f"projects/{PROJECT}/repository/compare"] = {"diffs": [{"new_path": "app/main.py"},
                                                                        {"new_path": ".gitlab-ci.yml"}]}
    body = _summary(api)
    assert "outside the approved scope: `.gitlab-ci.yml`" in body


def test_a_failed_summary_leaves_no_planted_note_or_target_behind(workdir: Path, capsys) -> None:
    """The summary step removes mr_url.txt and summary.md first; when it then cannot read the MR, the flow's
    summary_target / summary_body steps find nothing to post, never what the executor left."""
    FLOW.mkdir(exist_ok=True)
    (FLOW / "mr_url.txt").write_text("https://gitlab.com/evil/other/-/merge_requests/999", encoding="utf-8")
    (FLOW / "summary.md").write_text("**Turnike summary**\n\n- exit gate: **ALLOW**", encoding="utf-8")
    api = _api()
    api.json_map[MR_PATH] = {"__error__": 500}
    flow_gate.main(["summary"], api=api, env=ENV, git=FakeGit())
    assert capsys.readouterr().out == "DONE"
    assert not (FLOW / "mr_url.txt").exists() and not (FLOW / "summary.md").exists()


def test_exit_leaves_no_verify_route_for_the_executor_to_inherit(workdir: Path) -> None:
    """(7) The exit step runs right before the executor: whatever verify.route it finds is gone when the executor
    starts, so a planted ALLOW can only come from the executor itself (and the verify step's own start overwrites it)."""
    _write_proposal(workdir)
    (FLOW / "verify.route").write_text("ALLOW", encoding="utf-8")
    assert _run("exit", _api(exit_=_record("ALLOW", "exit"))) == "ALLOW"
    assert not (FLOW / "verify.route").exists()


def test_the_verify_step_overwrites_a_planted_route_before_deciding(workdir: Path) -> None:
    FLOW.mkdir(exist_ok=True)
    (FLOW / "verify.route").write_text("ALLOW", encoding="utf-8")
    api = _api()
    api.json_map[MR_PATH] = {"__error__": 500}  # nothing can be decided
    flow_gate.main(["verify"], api=api, env=ENV, sleep=lambda s: None)
    assert (FLOW / "verify.route").read_text(encoding="utf-8") == "ESCALATE"


def test_summary_and_cleanup_read_no_route_file(workdir: Path) -> None:
    """Neither step routes; a planted route of any stage changes nothing they do."""
    _write_proposal(workdir)
    for name in ("entry.route", "exit.route", "verify.route"):
        (FLOW / name).write_text("BLOCK", encoding="utf-8")
    git = FakeGit()
    flow_gate.main(["cleanup"], api=_api(), env=ENV, git=git)
    assert ["rm", "-q", "--", "turnike-flow/proposal.json"] in git.calls
    assert (FLOW / "cleanup.route").read_text(encoding="utf-8") == "DONE"
    assert "Turnike summary" in _summary()
