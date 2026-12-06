"""gate/approval.py: build, refuse, parse and bind the approval record of the manual turnike-approve job."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from gate import approval
from gate.approval_schema import ApprovalRecord, Approver
from gate.policy import load_policy
from gate.schema import DecisionRecord, PolicyFile, RuleExplanation

ROOT = Path(__file__).resolve().parents[1]
X7199 = ROOT / "tests" / "fixtures" / "x7199" / "exit.record.json"
POLICY_PATH = ROOT / "turnike-policy.yml"
PIPELINE = 2950057199
JOB = 17195299999
COMMIT = "30845c16" + "0" * 32
NOW = "2026-10-17T12:04:00+00:00"
PROPOSAL = {"actions": [{"tool": "edit_file", "args_summary": "update test_health to expect the version field",
                         "paths": ["tests/test_api.py"], "kind": "test_change"}],
            "justification": "PLAN: update that one assertion to include the version; no app code changes.",
            "summary": "Update test_health."}
MAINTAINER = Approver(username="berkay", id=101, access_level=40)


def _record() -> DecisionRecord:
    return DecisionRecord.model_validate_json(X7199.read_text(encoding="utf-8"))


def _policy() -> PolicyFile:
    """The repo policy with the approval threshold pinned to 40 (Maintainer): these tests exercise the role check
    at the library default; the repo file itself carries 30 for the showcase project (checked below)."""
    repo = load_policy(POLICY_PATH)
    return repo.model_copy(update={"approve": repo.approve.model_copy(update={"min_access_level": 40})})


def _input(**overrides) -> approval.ApprovalInput:
    values = {"mr_iid": 8, "pipeline": PIPELINE, "job_id": JOB, "commit": COMMIT, "approver": MAINTAINER,
              "record": _record(), "record_name": f"decisions/exit-8-{PIPELINE}.json", "proposal": PROPOSAL,
              "policy": _policy(), "environment": "turnike-approval"}
    return approval.ApprovalInput(**{**values, **overrides})


def test_receipt_ids_and_names() -> None:
    assert approval.approval_receipt_id(PIPELINE) == "A7199"
    assert approval.approval_receipt_id("12") == "A0012"
    assert approval.approval_receipt_id(None) is None and approval.approval_receipt_id("x1") is None
    assert approval.approval_name(8, PIPELINE) == f"decisions/approve-8-{PIPELINE}.json"


def test_role_names() -> None:
    assert approval.role_name(40) == "Maintainer (40)"
    assert approval.role_name(50) == "Owner (50)"
    assert approval.role_name(35) == "access level 35"
    assert approval.role_name(None) == "access level not read"


def test_x7199_is_approvable() -> None:
    assert approval.not_approvable(_record()) is None


@pytest.mark.parametrize(("change", "outcome"), [
    ({"decision": "ALLOW", "hard_rules_fired": (), "explanations": ()}, "nothing_to_approve"),
    ({"decision": "BLOCK"}, "block_is_final"),
    ({"gate_available": False}, "gate_unavailable"),
])
def test_records_that_cannot_be_approved(change: dict, outcome: str) -> None:
    found = approval.not_approvable(_record().model_copy(update=change))
    assert found is not None and found[0] == outcome and found[1]


def test_an_escalate_with_a_block_rule_is_final() -> None:
    record = _record()
    blocking = RuleExplanation(name="injection_block", kind="model", decision="BLOCK", title="t", reason="r",
                               headline="h", source="policy")
    found = approval.not_approvable(record.model_copy(update={"explanations": (*record.explanations, blocking)}))
    assert found is not None and found[0] == "block_is_final"


def test_a_maintainer_approves_x7199() -> None:
    result = approval.decide_approval(_input(), NOW)
    assert result.status == "approved" and result.outcome == "approved" and result.reason == ""
    assert result.receipt_id == "A7199" and result.mr_iid == 8 and result.pipeline == PIPELINE
    assert result.job_id == JOB and result.timestamp == NOW and result.environment == "turnike-approval"
    assert result.approver == MAINTAINER
    ref = result.approves
    assert ref is not None and ref.receipt_id == "X7199" and ref.decision == "ESCALATE"
    assert ref.rules == ("test_weakening_escalate", "outside_diff_escalate")
    assert ref.input_sha256 == _record().input_sha256 and ref.record_timestamp == _record().timestamp
    assert ref.proposal_sha256 == approval.proposal_digest(PROPOSAL) and ref.proposal_commit == COMMIT
    assert ref.policy_sha256 == approval.policy_digest(_policy())
    assert ref.record == f"decisions/exit-8-{PIPELINE}.json"


@pytest.mark.parametrize(("approver", "outcome"), [
    (Approver(username="dev", id=7, access_level=30), "approver_level"),
    (Approver(username="dev", id=7, access_level=None), "approver_level"),
    (Approver(username="", id=None, access_level=40), "approver_unknown"),
    (Approver(username="renovate", id=8, access_level=40, bot=True), "approver_bot"),
    (Approver(username="project_87538697_bot_1a2b", id=9, access_level=40), "approver_bot"),
    (Approver(username="ai-turnike-supervisor-gitlab-ai-hackathon", id=43380788, access_level=40), "approver_bot"),
])
def test_ineligible_approvers_are_refused(approver: Approver, outcome: str) -> None:
    result = approval.decide_approval(_input(approver=approver), NOW)
    assert result.status == "refused" and result.outcome == outcome and result.reason
    assert result.approves is not None  # the refusal still names the record it was asked for


def test_refusal_order_puts_the_record_first() -> None:
    block = _record().model_copy(update={"decision": "BLOCK"})
    result = approval.decide_approval(_input(record=block, approver=Approver(username="dev", id=7, access_level=30)), NOW)
    assert result.outcome == "block_is_final"


@pytest.mark.parametrize("missing", ["record", "proposal", "policy"])
def test_missing_inputs_are_refused(missing: str) -> None:
    result = approval.decide_approval(_input(**{missing: None}, problem=f"no {missing}"), NOW)
    assert result.status == "refused" and result.outcome == "inputs_missing" and missing in result.reason
    assert result.approves is None and result.receipt_id == "A7199"


def test_a_record_of_another_mr_is_refused() -> None:
    result = approval.decide_approval(_input(mr_iid=9), NOW)
    assert result.outcome == "inputs_missing" and "!8" in result.reason


def test_min_access_level_comes_from_the_policy(tmp_path: Path) -> None:
    text = POLICY_PATH.read_text(encoding="utf-8") + "\napprove:\n  min_access_level: 30\n"
    (tmp_path / "p.yml").write_text(text, encoding="utf-8")
    policy = load_policy(tmp_path / "p.yml")
    assert policy.approve.min_access_level == 30
    developer = Approver(username="dev", id=7, access_level=30)
    assert approval.decide_approval(_input(policy=policy, approver=developer), NOW).status == "approved"


def test_approve_policy_rejects_bad_values() -> None:
    base = _policy().model_dump()
    with pytest.raises(ValidationError):
        PolicyFile.model_validate({**base, "approve": {"min_access_level": 60}})
    with pytest.raises(ValidationError):
        PolicyFile.model_validate({**base, "approve": {"min_level": 40}})
    # Repo file: 30 (hackathon showcase project, everyone is a Developer); the schema default stays 40.
    assert load_policy(POLICY_PATH).approve.min_access_level == 30
    assert type(_policy().approve)().min_access_level == 40 and _policy().approve.min_access_level == 40


def test_parse_round_trip_and_rejections() -> None:
    record = approval.decide_approval(_input(), NOW)
    raw = record.model_dump_json()
    assert approval.parse_approval(raw) == record
    assert approval.parse_approval(raw.encode("utf-8")) == record
    assert approval.parse_approval(json.loads(raw)) == record
    for bad in (b"not json", b"[]", json.dumps({**json.loads(raw), "kind": "decision"}).encode("utf-8"),
                json.dumps({**json.loads(raw), "status": "maybe"}).encode("utf-8")):
        with pytest.raises(ValueError):
            approval.parse_approval(bad)


def test_binding_holds_only_for_the_same_record_plan_commit_and_policy() -> None:
    result = approval.decide_approval(_input(), NOW)
    record, policy = _record(), _policy()
    good = {"mr_iid": 8, "pipeline": PIPELINE, "record": record, "proposal_sha256": approval.proposal_digest(PROPOSAL),
            "proposal_commit": COMMIT, "policy_sha256": approval.policy_digest(policy)}
    assert approval.binding_problem(result, **good) is None
    assert approval.binding_problem(result, **{**good, "proposal_commit": COMMIT[:12]}) is None  # short sha
    changed = {
        "mr_iid": 9,
        "pipeline": PIPELINE + 1,
        "record": record.model_copy(update={"input_sha256": "0" * 64}),
        "proposal_sha256": "1" * 64,
        "proposal_commit": "deadbeef" * 5,
        "policy_sha256": "2" * 64,
    }
    for key, value in changed.items():
        problem = approval.binding_problem(result, **{**good, key: value})
        assert problem, key
    refused = approval.decide_approval(_input(approver=Approver(username="dev", id=7, access_level=30)), NOW)
    assert "refused" in str(approval.binding_problem(refused, **good))


def test_policy_digest_is_stable_and_tracks_content() -> None:
    policy = _policy()
    assert approval.policy_digest(policy) == approval.policy_digest(_policy())
    other = policy.model_copy(update={"autonomy": "assisted"})
    assert approval.policy_digest(other) != approval.policy_digest(policy)
    assert len(approval.proposal_digest(PROPOSAL)) == 64


def test_records_serialise_as_the_documented_shape() -> None:
    data = json.loads(approval.decide_approval(_input(), NOW).model_dump_json())
    assert {"version", "kind", "stage", "receipt_id", "status", "outcome", "reason", "mr_iid", "pipeline", "job_id",
            "timestamp", "approver", "approves", "environment"} == set(data)
    assert data["stage"] == "exit" and data["approves"]["stage"] == "exit"
    assert data["kind"] == "approval" and data["version"] == "1"
    assert ApprovalRecord.model_validate(data).approves.receipt_id == "X7199"
