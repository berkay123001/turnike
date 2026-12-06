"""An entry ESCALATE can be approved (2026-10-19): the manual turnike-approve-entry job binds a person's approval to
the CI entry record of the MR pipeline that held the text; the flow's entry step reads it and the agent starts."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from gate import approval, approve_cli, flow_approval
from gate.approval_check import check_approval
from gate.approval_receipt import render_approval_receipt
from gate.approval_schema import ApprovalCheck, ApprovedRef, Approver
from gate.policy import load_policy
from gate.receipt_parse import parse_receipt
from gate.schema import DecisionRecord
from tests.gitlab_fakes import FakeGitLab, deployment, deployments_path
from tests.test_flow_approval import USER, _policy_text
from tests.test_flow_gate import (  # noqa: F401 - workdir is a fixture
    ENV, HEAD_PIPELINE, HEAD_SHA, POLICY_PATH, PROJECT, ROOT, _api, _record, _run, workdir,
)

ENTRY_103 = ROOT / "tests" / "fixtures" / "sample_decisions" / "entry-103-20261014T181000Z.json"
PIPELINE = 2961234567
NOW = "2026-10-19T20:00:00+00:00"
APPROVE_JOB = 881


def _entry() -> DecisionRecord:
    return DecisionRecord.model_validate_json(ENTRY_103.read_text(encoding="utf-8"))


def _policy(tmp_path: Path):
    (tmp_path / "policy.yml").write_text(_policy_text(), encoding="utf-8")
    return load_policy(tmp_path / "policy.yml")


def _input(tmp_path: Path, **over) -> approval.ApprovalInput:
    base = dict(mr_iid=103, pipeline=PIPELINE, job_id=APPROVE_JOB, commit="", stage="entry",
                approver=Approver(username="berkay", id=101, access_level=40), record=_entry(),
                record_name=f"decisions/entry-103-{PIPELINE}.json", proposal=None, policy=_policy(tmp_path),
                environment="turnike-approval")
    return approval.ApprovalInput(**{**base, **over})


# ----------------------------------------------------------------------------- records and binding

def test_an_entry_hold_is_approved_without_a_proposal(tmp_path: Path) -> None:
    rec = approval.decide_approval(_input(tmp_path), NOW)
    assert rec.status == "approved" and rec.stage == "entry"
    assert rec.receipt_id == approval.approval_receipt_id(PIPELINE) == "A4567"
    ref = rec.approves
    assert ref is not None and ref.stage == "entry" and ref.receipt_id == "E4567"
    assert ref.proposal_sha256 == "" and ref.proposal_commit == ""
    assert ref.input_sha256 == _entry().input_sha256 and "injection_escalate" in ref.rules
    assert approval.approval_name(103, PIPELINE, "entry") == f"decisions/approve-entry-103-{PIPELINE}.json"


def test_an_exit_record_given_to_the_entry_job_is_refused(tmp_path: Path) -> None:
    exit_rec = _entry().model_copy(update={"stage": "exit"})
    rec = approval.decide_approval(_input(tmp_path, record=exit_rec), NOW)
    assert rec.status == "refused" and rec.outcome == "inputs_missing" and "exit record of !103" in rec.reason


def test_an_exit_approval_still_needs_its_proposal(tmp_path: Path) -> None:
    exit_rec = _entry().model_copy(update={"stage": "exit"})
    rec = approval.decide_approval(_input(tmp_path, stage="exit", record=exit_rec, commit="c0ffee00"), NOW)
    assert rec.status == "refused" and rec.outcome == "inputs_missing" and "exit proposal" in rec.reason


def test_entry_binding_holds_for_the_same_record_and_voids_for_another_input_or_stage(tmp_path: Path) -> None:
    rec = approval.decide_approval(_input(tmp_path), NOW)
    policy_sha = approval.policy_digest(_policy(tmp_path))
    bind = lambda **kw: approval.binding_problem(rec, **{"mr_iid": 103, "pipeline": PIPELINE, "record": _entry(),  # noqa: E731
                                                       "policy_sha256": policy_sha, "stage": "entry", **kw})
    assert bind() is None
    assert "older input" in bind(record=_entry().model_copy(update={"input_sha256": "f" * 64}))
    assert "pipeline" in bind(pipeline=PIPELINE + 1)
    assert "entry approval" in bind(stage="exit", record=_entry().model_copy(update={"stage": "exit"}))
    assert "policy changed" in bind(policy_sha256="e" * 64)


@pytest.mark.parametrize("fields, message", [
    ({"stage": "exit", "receipt_id": "X0001"}, "binds to the proposal"),
    ({"stage": "entry", "receipt_id": "E0001", "proposal_sha256": "a" * 64, "proposal_commit": "abcdef0"}, "no proposal"),
    ({"stage": "entry", "receipt_id": "X0001"}, "names a E receipt"),
])
def test_an_approved_ref_has_the_shape_of_its_stage(fields: dict, message: str) -> None:
    base = {"record": "decisions/x.json", "decision": "ESCALATE", "input_sha256": "0" * 64, "policy_sha256": "1" * 64}
    with pytest.raises(ValueError, match=message):
        ApprovedRef(**{**base, **fields})


# ----------------------------------------------------------------------------- the approve job (CLI)

def _workspace(tmp_path: Path) -> Path:
    (tmp_path / "decisions").mkdir(); (tmp_path / "turnike").mkdir()
    shutil.copy(ENTRY_103, tmp_path / "decisions" / f"entry-103-{PIPELINE}.json")
    (tmp_path / "turnike" / "policy.target.yml").write_text(_policy_text(), encoding="utf-8")
    return tmp_path


def _args(ws: Path, *extra: str) -> list[str]:
    return ["--stage", "entry", "--record", str(ws / "decisions" / f"entry-103-{PIPELINE}.json"),
            "--policy", str(ws / "turnike" / "policy.target.yml"), "--project", PROJECT, "--mr", "103",
            "--pipeline", str(PIPELINE), "--job-id", str(APPROVE_JOB), "--commit", HEAD_SHA, "--approver", "berkay",
            "--approver-id", "101", "--environment", "turnike-approval",
            "--out", str(ws / "decisions" / f"approve-entry-103-{PIPELINE}.json"),
            "--receipt", str(ws / "turnike" / "approve-receipt.md"), "--now", NOW, *extra]


def _cli_api() -> FakeGitLab:
    return FakeGitLab({"json": {"users/101": {"id": 101, "username": "berkay", "bot": False},
                                f"projects/{PROJECT}/members/all/101": {"id": 101, "access_level": 40},
                                "user": {"id": 77, "username": "turnike-token-user"},
                                f"projects/{PROJECT}/merge_requests/103/notes": []}})


def test_the_entry_approve_job_records_and_posts_an_approval_for_the_entry_receipt(tmp_path: Path, capsys) -> None:
    ws = _workspace(tmp_path)
    api = _cli_api()
    assert approve_cli.main(_args(ws), api=api) == 0
    rec = approval.parse_approval((ws / "decisions" / f"approve-entry-103-{PIPELINE}.json").read_bytes())
    assert rec.status == "approved" and rec.stage == "entry" and rec.approves.receipt_id == "E4567"
    receipt = (ws / "turnike" / "approve-receipt.md").read_text(encoding="utf-8")
    assert "approves E4567 · entry ESCALATE" in receipt and "turnike-approve-entry job 881" in receipt
    assert "Mention the flow again" in receipt and "plan     sha256" not in receipt
    assert f"approve-entry-103-{PIPELINE}.json" in receipt
    assert "approval A4567 approved by @berkay for E4567" in capsys.readouterr().out
    posted = [p for p in api.posts if p[0].endswith("/notes")]
    assert len(posted) == 1 and "APPROVED" in posted[0][1]["body"]
    parsed = parse_receipt(posted[0][1]["body"])
    assert parsed is not None and parsed.stage == "approve" and parsed.approves == "E4567"


def test_the_entry_job_refuses_a_developer_when_the_policy_asks_for_more(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    text = (ws / "turnike" / "policy.target.yml").read_text(encoding="utf-8")
    (ws / "turnike" / "policy.target.yml").write_text(text.replace("  min_access_level: 30\n", "  min_access_level: 40\n"),
                                                       encoding="utf-8")
    api = _cli_api(); api.json_map[f"projects/{PROJECT}/members/all/101"] = {"id": 101, "access_level": 30}
    assert approve_cli.main(_args(ws), api=api) == 1
    receipt = (ws / "turnike" / "approve-receipt.md").read_text(encoding="utf-8")
    assert "NOT APPROVED" in receipt and "Ask a maintainer to run turnike-approve-entry." in receipt


def test_the_exit_job_without_a_proposal_is_refused_not_a_traceback(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    argv = _args(ws); argv[argv.index("--stage") + 1] = "exit"
    assert approve_cli.main(argv, api=_cli_api()) == 1
    rec = approval.parse_approval((ws / "decisions" / f"approve-entry-103-{PIPELINE}.json").read_bytes())
    assert rec.outcome == "inputs_missing" and "proposal" in rec.reason


# ----------------------------------------------------------------------------- the flow's entry step

def _entry_approval_json(tmp_path: Path, record: dict) -> str:
    inp = approval.ApprovalInput(mr_iid=2, pipeline=HEAD_PIPELINE, job_id=APPROVE_JOB, commit="", stage="entry",
                                 approver=Approver(username="berkay", id=101, access_level=40),
                                 record=DecisionRecord.model_validate(record), record_name="decisions/entry.json",
                                 proposal=None, policy=_policy(tmp_path), environment="turnike-approval")
    return approval.decide_approval(inp, NOW).model_dump_json()


def _held_entry(tmp_path: Path, job_status: str | None = "success", record: dict | None = None) -> FakeGitLab:
    record = record or _record("ESCALATE", "entry")
    api = _api(entry=record)
    api.bytes_map[POLICY_PATH] = _policy_text()
    if job_status is not None:
        jobs = f"projects/{PROJECT}/pipelines/{HEAD_PIPELINE}/jobs"
        approve_job = {"id": APPROVE_JOB, "name": "turnike-approve-entry", "status": job_status, "user": dict(USER)}
        api.json_map[jobs] = [*api.json_map[jobs], approve_job]
        api.json_map[deployments_path(PROJECT)] = [deployment(approve_job)]  # it ran as the protected environment's deployment
        api.bytes_map[f"projects/{PROJECT}/jobs/{APPROVE_JOB}/artifacts/decisions/approve-entry-2-{HEAD_PIPELINE}.json"] = \
            _entry_approval_json(tmp_path, record)
    api.json_map[f"projects/{PROJECT}/members/all/101"] = {"__error__": 401}  # the flow reads anonymously
    return api


def test_a_held_entry_goes_on_when_a_person_approved_it(workdir, tmp_path) -> None:
    sleeps: list[float] = []
    assert _run("entry", _held_entry(tmp_path), sleeps=sleeps) == "ALLOW"
    assert sleeps == []  # approved before the flow was mentioned again: found at the first look
    assert json.loads((workdir / "turnike-flow" / "entry.decision.json").read_text())["decision"] == "ESCALATE"
    check = ApprovalCheck.model_validate_json((workdir / "turnike-flow" / "entry.approval.json").read_text())
    assert check.status == "approved" and check.stage == "entry" and check.approves == "E2019"
    assert check.approver == "berkay" and check.access_level is None
    lines = flow_approval.summary_lines(workdir / "turnike-flow")
    assert len(lines) == 1 and lines[0].startswith("- person approval of the entry ESCALATE: approved by @")


def test_a_held_entry_stays_held_when_nobody_approved(workdir, tmp_path) -> None:
    api = _held_entry(tmp_path, job_status="manual")
    assert _run("entry", api, sleeps=[]) == "ESCALATE"
    check = ApprovalCheck.model_validate_json((workdir / "turnike-flow" / "entry.approval.json").read_text())
    assert check.status == "skipped" and check.outcome == "skipped_not_run"


def test_an_entry_approval_for_another_input_is_void(workdir, tmp_path) -> None:
    api = _held_entry(tmp_path)
    other = {**_record("ESCALATE", "entry"), "input_sha256": "f" * 64}  # the text changed since the approval
    api.bytes_map[f"projects/{PROJECT}/jobs/555/artifacts/decisions/entry-2-{HEAD_PIPELINE}.json"] = json.dumps(other)
    assert _run("entry", api, sleeps=[]) == "ESCALATE"
    check = ApprovalCheck.model_validate_json((workdir / "turnike-flow" / "entry.approval.json").read_text())
    assert check.status == "void" and "older input" in check.reason


def test_a_forged_approve_entry_job_without_the_protected_environment_keeps_the_hold(workdir, tmp_path) -> None:
    """The MR author overrides turnike-approve-entry in the MR's own CI (same name, no `environment:`), lets it run
    and uploads a record naming themselves (external audit, 2026-10-20): GitLab lists no deployment of the
    protected environment for that job, so the flow's entry step keeps the hold."""
    api = _held_entry(tmp_path)
    api.json_map[deployments_path(PROJECT)] = []
    assert _run("entry", api, sleeps=[]) == "ESCALATE"
    check = ApprovalCheck.model_validate_json((workdir / "turnike-flow" / "entry.approval.json").read_text())
    assert check.status == "void" and check.outcome == "void_environment"
    assert check.reason == f"job {APPROVE_JOB} is not a deployment of the protected environment turnike-approval"
    assert flow_approval.summary_lines(workdir / "turnike-flow")[0].endswith(
        f"void: turnike-approve-entry did not run as a deployment of the protected environment ({check.reason})")


def test_an_exit_approval_cannot_release_an_entry_hold(workdir, tmp_path) -> None:
    api = _held_entry(tmp_path)
    jobs = f"projects/{PROJECT}/pipelines/{HEAD_PIPELINE}/jobs"
    api.json_map[jobs] = [j if j["name"] != "turnike-approve-entry" else {**j, "name": "turnike-approve"} for j in api.json_map[jobs]]
    assert _run("entry", api, sleeps=[]) == "ESCALATE"
    check = ApprovalCheck.model_validate_json((workdir / "turnike-flow" / "entry.approval.json").read_text())
    assert check.status == "skipped" and "turnike-approve-entry" in check.reason


def test_a_block_or_an_unavailable_entry_is_never_approved(workdir, tmp_path) -> None:
    assert _run("entry", _held_entry(tmp_path, record=_record("BLOCK", "entry")), sleeps=[]) == "BLOCK"
    assert not (workdir / "turnike-flow" / "entry.approval.json").exists()


def test_check_approval_names_the_entry_job_and_receipt(tmp_path: Path) -> None:
    record = _record("ESCALATE", "entry")
    policy = _policy(tmp_path)
    check = check_approval(FakeGitLab({}), PROJECT, 2, HEAD_PIPELINE, [], record, "", "", policy, stage="entry")
    assert (check.stage, check.status, check.approves) == ("entry", "skipped", "E2019")
    assert "turnike-approve-entry" in check.reason


def test_the_entry_approval_receipt_parses_like_the_exit_one(tmp_path: Path) -> None:
    rec = approval.decide_approval(_input(tmp_path), NOW)
    parsed = parse_receipt(render_approval_receipt(rec))
    assert parsed is not None and parsed.outcome == "APPROVED" and parsed.approves == "E4567"


def test_the_ledger_links_an_entry_approval_to_the_entry_hold_it_names(tmp_path: Path) -> None:
    """A real posted entry hold (E9841, pipeline 2961079841) and an approval rendered for that pipeline."""
    from dataclasses import replace

    from gate.receipt_parse import link_approvals
    from tests.test_receipt_parse import placed

    hold = placed("entry_escalate_allow_min", mr=6, at="2026-10-19T00:00:00Z", nid=1)
    assert (hold.stage, hold.decision_id, hold.pipeline) == ("entry", "E9841", 2961079841)
    rec = approval.decide_approval(_input(tmp_path, mr_iid=6, pipeline=2961079841,
                                          record=_entry().model_copy(update={"mr_iid": 6})), NOW)
    approval_receipt = parse_receipt(render_approval_receipt(rec))
    assert approval_receipt is not None and approval_receipt.approves == "E9841"
    posted = replace(approval_receipt, project=hold.project, mr_iid=6, created_at="2026-10-19T00:05:00Z", note_id=2)
    linked_hold, linked_approval = link_approvals([hold, posted])
    assert linked_hold.approval_id == "A9841" and linked_hold.approved_by == "berkay"
    assert linked_approval.approves == "E9841"
