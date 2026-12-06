"""turnike-verify after an exit ESCALATE: the trusted approval re-check, the decision and the receipt.

With a maintainer's approval the plan counts as approved and the receipt reads "Post-execution verified" and
names the approval; without one the verify stage says the approval step was skipped and never invents one.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import gate.verify_collect as verify_collect
from gate.approval_check import check_approval
from gate.approval_text import check_sentence
from gate.ci_receipt import render_receipt
from gate.export_design import export_design
from gate.cli import main as cli_main
from gate.flow_verify import local_record, unchecked_approval
from gate.schema import DecisionRecord
from gate.verify import VerifyInput, verify_decision
from tests import approval_fakes as af
from tests import verify_fakes as vf
from tests.gitlab_fakes import deployment, deployments_path

X = f"X{vf.EXIT_PIPELINE % 10000:04d}"
A = f"A{vf.EXIT_PIPELINE % 10000:04d}"
ZWSP = "​"


@pytest.fixture(autouse=True)
def _no_scanners(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(verify_collect, "collect_security", vf.fake_security)


def _decide(api: Any) -> tuple[DecisionRecord, dict[str, Any]]:
    bundle, plan = verify_collect.collect_bundle(api, vf.PROJECT, vf.IID, vf.SHA, vf.BRANCH, vf.PIPELINE,
                                                 vf.VERIFY_JOB, policy=af.POLICY)
    inp = VerifyInput(mr_iid=vf.IID, commit=vf.SHA, plan=plan, changes=verify_collect.change_set(bundle),
                      outcome=verify_collect.outcome_of(bundle))
    return verify_decision(inp, af.POLICY, now=vf.NOW), bundle


def _receipt(record: DecisionRecord) -> str:
    stable = record.model_copy(update={"latency_ms": 1.0})
    return render_receipt(stable, None, str(vf.ROOT / "turnike-policy.yml"), str(vf.PIPELINE), f"V{vf.PIPELINE % 10000:04d}")


def _check(api: Any, require_level: bool = True, **overrides: Any):
    jobs = api.json_map[f"{vf.P}/pipelines/{vf.EXIT_PIPELINE}/jobs"]
    args = {"record": af.escalate_record(), "plan_sha256": af.approval.proposal_digest(af.gated_proposal()),
            "proposal_commit": vf.PROPOSAL_SHA, "policy": af.POLICY, **overrides}
    return check_approval(api, vf.PROJECT, vf.IID, vf.EXIT_PIPELINE, jobs, args["record"], args["plan_sha256"],
                          args["proposal_commit"], args["policy"], require_level)


# ----------------------------------------------------------------------------- the trusted re-check

def test_a_maintainer_approval_holds() -> None:
    check = _check(af.escalated_api(af.approve_job()))
    assert check.status == "approved" and check.outcome == "approved"
    assert (check.receipt_id, check.approves, check.approver, check.approver_id) == (A, X, "berkay", 101)
    assert check.access_level == 40 and check.approved_at == af.APPROVED_AT and check.job_id == af.APPROVE_JOB


@pytest.mark.parametrize(("job", "outcome"), [
    (None, "skipped_no_job"),
    (af.approve_job("manual"), "skipped_not_run"),
    (af.approve_job("skipped"), "skipped_not_run"),
    (af.approve_job("failed"), "skipped_job_failed"),
    (af.approve_job("canceled"), "skipped_job_failed"),
])
def test_no_approval_is_skipped_never_invented(job: Any, outcome: str) -> None:
    check = _check(af.escalated_api(job))
    assert check.status == "skipped" and check.outcome == outcome and check.approver == ""
    assert check.approves == X and check.receipt_id == A


def test_void_when_the_record_cannot_be_read() -> None:
    api = af.escalated_api(af.approve_job())
    api.bytes_map[af.APPROVAL_PATH] = "{not json"
    assert _check(api).outcome == "void_unreadable"
    del api.bytes_map[af.APPROVAL_PATH]
    assert _check(api).outcome == "void_unreadable"


@pytest.mark.parametrize(("overrides", "needle"), [
    ({"record": {**af.escalate_record(), "input_sha256": "0" * 64}}, "older input"),
    ({"plan_sha256": "1" * 64}, "another plan"),
    ({"proposal_commit": "deadbeef" * 5}, "commit"),
    ({"policy": af.POLICY.model_copy(update={"autonomy": "assisted"})}, "policy changed"),
    ({"record": {**af.escalate_record(), "decision": "BLOCK"}}, "BLOCK is final"),
    ({"record": {**af.escalate_record(), "gate_available": False}}, "failed closed"),
])
def test_void_when_it_does_not_bind(overrides: dict, needle: str) -> None:
    check = _check(af.escalated_api(af.approve_job()), **overrides)
    assert check.status == "void" and check.outcome == "void_binding" and needle in check.reason


def test_void_when_a_refusal_was_uploaded_by_a_green_job() -> None:
    refused = af.approval_record(level=30)
    assert refused.status == "refused"
    check = _check(af.escalated_api(af.approve_job(), record=refused))
    assert check.outcome == "void_binding" and "refused" in check.reason


@pytest.mark.parametrize(("job", "level", "needle"), [
    (af.approve_job(user={"id": 202, "username": "mallory", "bot": False}), 40, "@mallory ran the job"),
    (af.approve_job(user={"id": 101, "username": "berkay", "bot": True}), 40, "bot"),
    (af.approve_job(), 30, "Developer (30)"),
])
def test_void_when_the_person_does_not_hold(job: dict, level: int, needle: str) -> None:
    check = _check(af.escalated_api(job, level=level))
    assert check.status == "void" and check.outcome == "void_approver" and needle in check.reason


def test_only_an_anonymous_reader_may_skip_the_role_check() -> None:
    api = af.escalated_api(af.approve_job(), level=None)  # members API: HTTP 401
    anonymous = _check(api, require_level=False)
    assert anonymous.status == "approved" and anonymous.access_level is None
    with_token = _check(api)
    assert with_token.outcome == "void_approver" and "could not be read (HTTP 401)" in with_token.reason


@pytest.mark.parametrize(("status", "needle"), [(404, "not a member"), (429, "HTTP 429"), (500, "HTTP 500")])
def test_any_other_members_error_voids_the_approval(status: int, needle: str) -> None:
    api = af.escalated_api(af.approve_job())
    api.json_map[af.MEMBER_PATH] = {"__error__": status}
    for require_level in (True, False):
        check = _check(api, require_level=require_level)
        assert check.status == "void" and check.outcome == "void_approver" and needle in check.reason


def test_the_users_api_bot_flag_counts() -> None:
    api = af.escalated_api(af.approve_job())
    api.json_map[f"users/{af.APPROVER['id']}"] = {"id": af.APPROVER["id"], "username": "berkay", "bot": True}
    check = _check(api)
    assert check.outcome == "void_approver" and "bot" in check.reason


def test_the_approval_time_comes_from_the_jobs_api() -> None:
    job = {**af.approve_job(), "finished_at": "2026-10-15T16:44:00+00:00"}
    assert _check(af.escalated_api(job)).approved_at == "2026-10-15T16:44:00+00:00"


def test_a_forged_record_with_markdown_is_unreadable() -> None:
    import json as _json

    forged = _json.loads(af.approval_record().model_dump_json())
    for change in ({"timestamp": "\n/merge\nxx T12:00"}, {"receipt_id": "A1\n/merge"},
                   {"approver": {**forged["approver"], "username": "x\n/merge"}}):
        api = af.escalated_api(af.approve_job())
        api.bytes_map[af.APPROVAL_PATH] = _json.dumps({**forged, **change})
        assert _check(api).outcome == "void_unreadable", change


# ----------------------------------------------------------------------------- the protected environment (2026-10-20)

def test_an_approve_job_listed_as_a_deployment_of_the_protected_environment_holds() -> None:
    api = af.escalated_api(af.approve_job())
    assert api.json_map[af.DEPLOYMENTS_PATH] == [deployment(af.approve_job())]
    check = _check(api)
    assert check.status == "approved" and check.outcome == "approved" and check.job_id == af.APPROVE_JOB


def test_void_when_the_green_approve_job_deployed_nothing() -> None:
    """The MR's CI overrides turnike-approve (same name, no `environment:`), runs it automatically and uploads a
    record naming the author (external audit, 2026-10-20): GitLab lists no deployment for that job."""
    api = af.escalated_api(af.approve_job())
    api.json_map[af.DEPLOYMENTS_PATH] = []
    for require_level in (True, False):  # turnike-verify and the flow alike
        check = _check(api, require_level=require_level)
        assert check.status == "void" and check.outcome == "void_environment"
        assert check.reason == f"job {af.APPROVE_JOB} is not a deployment of the protected environment turnike-approval"
        assert (check.approver, check.approver_id, check.job_id) == ("berkay", 101, af.APPROVE_JOB)
    assert check_sentence(check) == (f"void: turnike-approve did not run as a deployment of the protected environment "
                                     f"({check.reason})")


def test_void_when_the_deployment_is_of_another_job_or_environment() -> None:
    other_job = {**af.approve_job(), "id": af.APPROVE_JOB + 1}
    mine = deployment(af.approve_job())
    listings = [[deployment(other_job)], [deployment(af.approve_job(), environment="staging")],
                [{**mine, "status": "failed"}], [{**mine, "deployable": {**mine["deployable"], "status": "failed"}}],
                [{**mine, "deployable": None}], ["not a deployment"], {"not": "a list"}]
    for listed in listings:
        api = af.escalated_api(af.approve_job())
        api.json_map[af.DEPLOYMENTS_PATH] = listed
        assert _check(api).outcome == "void_environment", listed
    api = af.escalated_api(af.approve_job())
    api.json_map[af.DEPLOYMENTS_PATH] = [deployment(other_job), deployment(af.approve_job())]  # among others: fine
    assert _check(api).outcome == "approved"


@pytest.mark.parametrize("status", [500, 404, 403, 401])
def test_void_when_the_deployments_cannot_be_listed(status: int) -> None:
    api = af.escalated_api(af.approve_job())
    api.json_map[af.DEPLOYMENTS_PATH] = {"__error__": status}
    check = _check(api, require_level=True)  # with a token every error is void
    assert check.status == "void" and check.outcome == "void_unreadable"
    assert check.reason == f"the deployments of turnike-approval could not be listed (HTTP {status})"
    flow = _check(api, require_level=False)  # the flow's reader may be refused (401/403): unchecked, like members
    assert (flow.status == "approved") == (status in (401, 403))


def test_the_deployments_api_is_asked_for_the_environment_the_target_policy_names() -> None:
    asked: list[tuple[str, dict]] = []
    api = af.escalated_api(af.approve_job())
    inner = api.get_json

    def noted(path: str, params: dict | None = None):
        asked.append((path, dict(params or {})))
        return inner(path, params)

    api.get_json = noted  # type: ignore[method-assign]
    assert _check(api).outcome == "approved"
    assert asked.count((af.DEPLOYMENTS_PATH, {"environment": "turnike-approval", "status": "success", "per_page": 100,
                                              "order_by": "id", "sort": "desc"})) == 1
    team = af.POLICY.model_copy(update={"approve": af.POLICY.approve.model_copy(update={"environment": "team/approval"})})
    record = af.approval_record(policy=team)  # bound to that policy's digest, so only the environment differs
    api = af.escalated_api(af.approve_job(), record=record)
    assert _check(api, policy=team).outcome == "void_environment"  # deployed to turnike-approval, team/approval expected
    api.json_map[af.DEPLOYMENTS_PATH] = [deployment(af.approve_job(), environment="team/approval")]
    assert _check(api, policy=team).outcome == "approved"


def test_the_policy_default_environment_is_the_one_the_approve_jobs_deploy_to() -> None:
    """approve.environment defaults to the environment of turnike-approve / turnike-approve-entry in this project's
    CI and of the component's `approval_environment` input, so a target policy without the key checks the right one."""
    import yaml
    from gate.schema import ApprovePolicy

    own = yaml.safe_load((vf.ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    head = (vf.ROOT / "templates" / "turnike.yml").read_text(encoding="utf-8").split("\n---\n", 1)[0]
    component_default = yaml.safe_load(head)["spec"]["inputs"]["approval_environment"]["default"]
    assert ApprovePolicy().environment == "turnike-approval" == component_default
    own_jobs = (own["turnike-approve"], own["turnike-approve-entry"])
    assert {job["environment"]["name"] for job in own_jobs} == {"turnike-approval"}
    assert af._REPO_POLICY.approve.environment == "turnike-approval"
    with pytest.raises(ValueError):
        ApprovePolicy(environment="-not/an/environment")


# ----------------------------------------------------------------------------- verify decisions and receipts

def test_approved_escalate_is_verified_and_names_the_approval() -> None:
    record, bundle = _decide(af.escalated_api(af.approve_job()))
    assert record.decision == "ALLOW" and record.hard_rules_fired == ()
    assert record.verify is not None and record.verify.facts.plan_approved is True
    assert record.verify.approval is not None and record.verify.approval.status == "approved"
    assert bundle["approval"]["status"] == "approved"
    assert any(r.startswith("Person approval: approved by @berkay (Maintainer)") for r in record.reasons)
    receipt = _receipt(record)
    assert f"**Post-execution verified.** The change matches the plan @{ZWSP}berkay approved for {X}." in receipt
    assert f"human  @berkay (Maintainer) · {A} · 2026-10-15 16:41 UTC" in receipt  # inside the fence
    assert f"**Approval** approved by @{ZWSP}berkay (Maintainer) at 2026-10-15 16:41 UTC · receipt {A} for {X}" in receipt


def test_unapproved_escalate_reports_the_skipped_step(tmp_path: Path) -> None:
    record, bundle = _decide(af.escalated_api(None))
    assert record.decision == "BLOCK" and "verify_plan_not_approved" in record.hard_rules_fired
    check = record.verify.approval
    assert check is not None and check.status == "skipped" and check.approver == "" and check.approver_id is None
    assert bundle["approval"]["outcome"] == "skipped_no_job"
    statements = [g.statement for g in record.grounds if g.question == "verify_plan_not_approved"]
    assert any(s.startswith(f"approval skipped: {X} was held for a person") for s in statements)
    receipt = _receipt(record)
    assert f"**Approval** skipped: {X} was held for a person and this pipeline has no turnike-approve job" in receipt
    assert f"human  skipped · no turnike-approve job for {X}" in receipt
    assert "Post-execution verified" not in receipt and "approved by" not in receipt


def test_a_void_approval_never_counts() -> None:
    record, _ = _decide(af.escalated_api(af.approve_job(), level=30))
    assert record.decision == "BLOCK" and record.verify.approval.status == "void"
    assert "**Approval** void: the approval of" in _receipt(record)


def test_an_approved_plan_is_still_checked_against_what_was_done() -> None:
    record, _ = _decide(af.escalated_api(af.approve_job(), diff=[*vf.load("diff-6780e923.json"), vf.CI_EDIT]))
    assert record.decision == "BLOCK" and "verify_outside_plan" in record.hard_rules_fired
    assert record.verify.approval.status == "approved"
    receipt = _receipt(record)
    assert "Stopped after execution." in receipt and "**Approval** approved by" in receipt


def test_allow_exit_records_carry_no_approval_block() -> None:
    record, bundle = _decide(vf.mr10_api())
    assert record.decision == "ALLOW" and record.verify.approval is None and "approval" not in bundle
    assert "approval" not in json.loads(record.model_dump_json())["verify"]
    receipt = _receipt(record)
    assert "**Approval**" not in receipt and "**Verified.** The change matches the approved plan." in receipt


def test_bundle_replay_reproduces_the_approved_decision(tmp_path: Path) -> None:
    _, bundle = _decide(af.escalated_api(af.approve_job()))
    path, out = tmp_path / "bundle.json", tmp_path / "verify.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    plan_dir = af.exit_dir(tmp_path)
    args = ["verify", "--mr", str(vf.IID), "--commit", vf.SHA, "--plan", str(plan_dir), "--bundle", str(path),
            "--policy", str(vf.ROOT / "turnike-policy.yml"), "--out", str(out), "--now", vf.NOW]
    assert cli_main(args) == 0
    replayed = DecisionRecord.model_validate_json(out.read_text(encoding="utf-8"))
    assert replayed.verify.approval.status == "approved"
    path.write_text(json.dumps({k: v for k, v in bundle.items() if k != "approval"}), encoding="utf-8")
    assert cli_main(args) == 20  # the same replay without the collected approval: plan not approved


def test_the_flow_recompute_sees_the_same_approval() -> None:
    api = af.escalated_api(af.approve_job(), level=None)  # the flow reads anonymously: no members API
    pipeline = {"id": vf.PIPELINE, "status": "success"}
    record = local_record(api, vf.PROJECT, vf.IID, vf.SHA, vf.BRANCH, pipeline, vf.PROPOSAL_SHA, af.POLICY)
    assert record.decision == "ALLOW" and record.verify.approval.status == "approved"
    assert unchecked_approval(record)  # its role was not re-read: the flow needs the CI verify record too


@pytest.mark.parametrize(("ci", "word"), [(None, "ESCALATE"), ("ALLOW", "ALLOW"), ("BLOCK", "BLOCK")])
def test_the_flow_needs_the_ci_verify_record_for_an_unchecked_role(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                    ci: str | None, word: str) -> None:
    import gate.flow_verify as flow_verify

    api = af.escalated_api(af.approve_job(), level=None)
    # The head is re-read after the verdict (2026-10-20, external audit): still the judged commit here.
    api.json_map[f"{vf.P}/merge_requests/{vf.IID}"] = {"iid": vf.IID, "source_branch": vf.BRANCH, "sha": vf.SHA}
    api.json_map[f"{vf.P}/repository/branches/demo%2Fclean-v2"] = {"commit": {"id": vf.SHA}}
    monkeypatch.setattr(flow_verify, "trusted_proposal", lambda workdir: vf.PROPOSAL_SHA)
    monkeypatch.setattr(flow_verify, "wait_pipeline", lambda *a, **k: {"id": vf.PIPELINE, "status": "success"})
    monkeypatch.setattr(flow_verify, "ci_word", lambda *a, **k: ci)
    route = flow_verify.verify_head(api, vf.PROJECT, vf.IID, {"source_branch": vf.BRANCH}, vf.SHA, af.POLICY,
                                    lambda *a: ("gone", None, None), lambda s: None, tmp_path, 1.0, 1.0)
    assert route == word
    summary = json.loads((tmp_path / "verify.decision.json").read_text(encoding="utf-8"))
    assert ("approver role not re-checked" in summary["reasons"][-1]) == (ci is None)


def test_pages_export_shows_the_approval_in_the_audit() -> None:
    approved, _ = _decide(af.escalated_api(af.approve_job()))
    design = export_design(approved, None, {"id": "V3260"}, af.POLICY)
    assert design["audit"]["approval"].startswith("approved by @berkay (Maintainer)")
    assert design["approval_note"] == design["audit"]["approval"] and design["decision"] == "ALLOW"
    assert design["headline"].startswith("Post-execution verified.")
    plain, _ = _decide(vf.mr10_api())
    assert "approval_note" not in export_design(plain, None, {"id": "V3260"}, af.POLICY)


def test_forbidden_members_api_is_unchecked_for_the_flow_but_void_with_a_token() -> None:
    """The Duo sandbox's requests carry the flow account, which may not read other members: HTTP 403. The flow treats
    it like 401 (level unchecked, the approve job and turnike-verify hold the token); turnike-verify voids it."""
    api = af.escalated_api(af.approve_job(), level=None)
    api.json_map[af.MEMBER_PATH] = {"__error__": 403}
    flow = _check(api, require_level=False)
    assert flow.status == "approved" and flow.access_level is None
    with_token = _check(api, require_level=True)
    assert with_token.outcome == "void_approver" and "could not be read (HTTP 403)" in with_token.reason



def test_refused_deployments_list_is_unchecked_for_the_flow_but_void_with_a_token() -> None:
    """The Duo sandbox's reader may be refused the Deployments API like the members API (2026-10-20): the flow's
    lenient mode (require_level=False) accepts it, because its wait only lets the executor run on the MR branch and
    turnike-verify re-checks with the token; any other error, and every error with a token, is void."""
    api = af.escalated_api(af.approve_job())
    for status in (401, 403):
        api.json_map[deployments_path(vf.PROJECT)] = {"__error__": status}
        assert _check(api, require_level=False).status == "approved"
        with_token = _check(api, require_level=True)
        assert with_token.outcome == "void_unreadable" and f"HTTP {status}" in with_token.reason
    api.json_map[deployments_path(vf.PROJECT)] = {"__error__": 500}
    assert _check(api, require_level=False).outcome == "void_unreadable"
