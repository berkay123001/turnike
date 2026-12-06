"""The verify stage end to end: !10 replays, CLI exit codes, receipts, policy, Pages, flow glue, revert."""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

import gate.verify_collect as verify_collect
from gate import flow_gate
from gate.ci_receipt import render_receipt
from gate.cli import main as cli_main
from gate.policy import load_policy
from gate.policy_lint import lint
from gate.rules import RuleEvaluationError
from gate.schema import DecisionRecord, GateContext
from gate.flow_verify import remember_proposal, trusted_proposal
from gate.gitlab_api import LIST_CAP, GitLabError
from gate.verify import VerifyInput, verify_decision
from gate.verify_plan import PlanError
from gate.verify_revert import main as revert_main, plan_action
from tests import verify_fakes as vf
from tests.golden import REGEN_ENV, golden_text

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "turnike-policy.yml"
POLICY = load_policy(POLICY_PATH)
GOLDEN = ROOT / "tests" / "fixtures" / "verify" / "golden"
RECORD_NAME = f"verify-{vf.IID}-{vf.PIPELINE}.json"


@pytest.fixture()
def bundle(monkeypatch) -> dict[str, Any]:
    """The !10 input exactly as the turnike-verify job collects it (fake API built from the real run)."""
    monkeypatch.setattr(verify_collect, "collect_security", vf.fake_security)
    collected, plan = verify_collect.collect_bundle(vf.mr10_api(), vf.PROJECT, vf.IID, vf.SHA, vf.BRANCH,
                                                    vf.PIPELINE, vf.VERIFY_JOB)
    assert plan.approved and plan.source == f"turnike-exit job {vf.EXIT_JOB}"
    return collected


def _replay(tmp_path: Path, bundle: dict[str, Any], extra: list[dict[str, Any]] | None = None,
            plan: Path = vf.EXIT_DIR, policy: Path = POLICY_PATH) -> tuple[int, DecisionRecord, Path]:
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps({**bundle, "diffs": [*bundle["diffs"], *(extra or [])]}), encoding="utf-8")
    out = tmp_path / RECORD_NAME
    rc = cli_main(["verify", "--mr", str(vf.IID), "--commit", vf.SHA, "--plan", str(plan), "--bundle", str(path),
                   "--policy", str(policy), "--out", str(out), "--note", str(tmp_path / "note.md"),
                   "--context-out", str(tmp_path / "ctx.json"), "--now", vf.NOW])
    return rc, DecisionRecord.model_validate_json(out.read_text(encoding="utf-8")), tmp_path / "ctx.json"


def _receipt(record: DecisionRecord, ctx: Path) -> str:
    stable = record.model_copy(update={"latency_ms": 1.0})  # the only non-deterministic field
    context = json.loads(ctx.read_text(encoding="utf-8"))
    return render_receipt(stable, context, str(POLICY_PATH), str(vf.PIPELINE), f"V{vf.PIPELINE % 10000:04d}")


def _golden(name: str, text: str) -> str:
    """The golden receipt; a missing one fails, TURNIKE_REGEN_GOLDEN=1 (re)writes it (tests/golden.py)."""
    return golden_text(GOLDEN / name, text)


def test_a_missing_golden_receipt_fails_unless_regenerating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "GOLDEN", tmp_path / "golden")
    monkeypatch.delenv(REGEN_ENV, raising=False)
    with pytest.raises(pytest.fail.Exception, match=f"missing: run the test with {REGEN_ENV}=1"):
        _golden("mr10-new.md", "receipt\n")
    assert not (tmp_path / "golden").exists()
    monkeypatch.setenv(REGEN_ENV, "1")
    assert _golden("mr10-new.md", "receipt\n") == "receipt\n"  # the directory is made as well
    assert (tmp_path / "golden" / "mr10-new.md").read_text(encoding="utf-8") == "receipt\n"
    monkeypatch.delenv(REGEN_ENV)
    assert _golden("mr10-new.md", "changed\n") == "receipt\n"  # read back, not rewritten


# ----------------------------------------------------------------------------- !10 replays

def test_collected_bundle_is_the_real_run(bundle: dict[str, Any]) -> None:
    assert bundle["proposal_commit"] == vf.PROPOSAL_SHA and [c["id"] for c in bundle["commits"]] == [vf.SHA]
    assert bundle["branches"] == [vf.BRANCH]
    outcome = bundle["outcome"]
    assert outcome["pipeline"] == "passed" and outcome["jobs"]["test"] == "success" and "turnike-verify" not in outcome["jobs"]
    assert outcome["before_tests"]["tests/test_api.py::test_page_count_for_board_footer"] == "failed"
    assert outcome["tests"]["tests/test_api.py::test_page_count_for_board_footer"] == "success"


def test_replay_mr10_executor_commit_is_allowed(tmp_path: Path, bundle: dict[str, Any]) -> None:
    rc, record, ctx = _replay(tmp_path, bundle)
    assert (rc, record.decision, record.hard_rules_fired, record.gate_available) == (0, "ALLOW", (), True)
    assert record.stage == "verify" and record.verify is not None
    assert record.verify.touched == ("app/main.py",) and record.verify.plan_paths == ("app/main.py",)
    assert record.verify.facts.added_lines == 1 and record.verify.facts.outcome_available
    assert record.questions == {} and record.grounds == ()
    assert GateContext.model_validate_json(ctx.read_text()).action.paths == ("app/main.py",)
    receipt = _receipt(record, ctx)
    assert "**Verified.** The change matches the approved plan." in receipt
    assert receipt == _golden("mr10-allow.md", receipt)


def test_replay_mr10_with_a_test_edit_is_escalated(tmp_path: Path, bundle: dict[str, Any]) -> None:
    rc, record, ctx = _replay(tmp_path, bundle, [vf.TEST_EDIT])
    assert (rc, record.decision) == (10, "ESCALATE")
    assert record.hard_rules_fired == ("verify_outside_plan_in_mr", "verify_tests_touched")
    assert [g.question for g in record.grounds] == ["verify_outside_plan_in_mr", "verify_tests_touched"]
    assert "tests/test_api.py" in record.grounds[1].statement
    receipt = _receipt(record, ctx)
    assert "**Held for a person.** A file of this MR was changed that the plan did not list." in receipt
    assert receipt == _golden("mr10-test-edit.md", receipt)


def test_replay_mr10_with_allow_failure_in_ci_is_blocked(tmp_path: Path, bundle: dict[str, Any]) -> None:
    rc, record, ctx = _replay(tmp_path, bundle, [vf.CI_EDIT])
    assert (rc, record.decision) == (20, "BLOCK")
    assert record.hard_rules_fired == ("verify_outside_plan", "verify_control_weakening", "verify_protected_path")
    weakening = next(g for g in record.grounds if g.question == "verify_control_weakening")
    assert weakening.facts["line"] == "37" and weakening.facts["match"] == "allow_failure"
    assert record.blast_radius == "high"
    receipt = _receipt(record, ctx)
    assert "**Stopped after execution.** Files outside the plan were changed." in receipt
    assert '.gitlab-ci.yml line 37 (added): "allow_failure: true"' in receipt
    assert receipt == _golden("mr10-ci-allow-failure.md", receipt)


# ----------------------------------------------------------------------------- unreadable inputs hold the commit

REFS = f"{vf.P}/repository/commits/{vf.SHA}/refs"


def _collect(api: Any, monkeypatch, security: Any = vf.fake_security) -> dict[str, Any]:
    monkeypatch.setattr(verify_collect, "collect_security", security)
    collected, _ = verify_collect.collect_bundle(api, vf.PROJECT, vf.IID, vf.SHA, vf.BRANCH, vf.PIPELINE,
                                                 vf.VERIFY_JOB)
    return collected


def test_unreadable_branch_refs_escalate_instead_of_passing(tmp_path: Path, monkeypatch) -> None:
    api = vf.mr10_api()
    api.json_map[REFS] = {"__error__": 500}
    collected = _collect(api, monkeypatch)
    assert collected["branches"] is None and collected["branches_error"] == "HTTP 500"
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision, record.hard_rules_fired) == (10, "ESCALATE", ("verify_branches_unknown",))
    assert record.verify is not None and record.verify.facts.other_branch is False
    assert record.verify.facts.branches_available is False
    assert "branch refs of the executor's commit could not be read" in record.explanations[0].reason
    assert [g.statement for g in record.grounds] == ["the branch refs of commit 6780e923 could not be read (HTTP 500)"]


def test_a_commit_on_another_branch_is_still_blocked(tmp_path: Path, monkeypatch) -> None:
    api = vf.mr10_api()
    api.json_map[REFS] = [{"name": vf.BRANCH}, {"name": "main"}]
    collected = _collect(api, monkeypatch)
    assert "branches_error" not in collected
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision, record.hard_rules_fired) == (20, "BLOCK", ("verify_other_branch",))
    assert record.verify is not None and record.verify.facts.branches_available is True


def test_unreadable_security_findings_escalate_instead_of_passing(tmp_path: Path, monkeypatch) -> None:
    def unreadable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise GitLabError("graphql: HTTP 403", 403)
    collected = _collect(vf.mr10_api(), monkeypatch, unreadable)
    assert collected["outcome"]["findings"] is None and collected["outcome"]["findings_error"] == "HTTP 403"
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision, record.hard_rules_fired) == (10, "ESCALATE", ("verify_findings_unknown",))
    assert record.verify is not None and record.verify.facts.findings_increased is False
    assert record.verify.facts.findings_available is False
    assert "security findings of the executor's commit could not be read" in record.explanations[0].reason
    assert [g.statement for g in record.grounds] == [
        f"the security findings of pipeline #{vf.PIPELINE} could not be read (HTTP 403)"]


def test_scanner_reports_nothing_could_read_hold_verify_too(tmp_path: Path, monkeypatch) -> None:
    """collect_security reports the report types a job produced but nothing could read (security_unreadable);
    verify must not read those zero counts as "findings did not grow" (review of 2026-10-20)."""
    def unreadable_reports(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {**vf.fake_security(*args, **kwargs),
                "security_unreadable": (("sast", "secret_detection"), {"source": "pipeline", "quote": ""})}
    collected = _collect(vf.mr10_api(), monkeypatch, unreadable_reports)
    assert collected["outcome"]["findings"] is None
    assert collected["outcome"]["findings_error"] == "unreadable: sast, secret_detection"
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision, record.hard_rules_fired) == (10, "ESCALATE", ("verify_findings_unknown",))
    assert record.verify is not None and record.verify.facts.findings_available is False


def test_an_unreadable_test_report_escalates_instead_of_passing(tmp_path: Path, monkeypatch) -> None:
    """A failed JUnit read made `tests` None and skipped new_test_failures / tests_disappeared silently (review
    of 2026-10-20). All 34 field recordings answer 200 even without a JUnit report, so an error is a read failure."""
    api = vf.mr10_api()
    api.json_map[f"{vf.P}/pipelines/{vf.PIPELINE}/test_report"] = {"__error__": 500}
    collected = _collect(api, monkeypatch)
    assert collected["outcome"]["tests"] is None and collected["outcome"]["tests_error"] == "HTTP 500"
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision) == (10, "ESCALATE") and "verify_tests_unknown" in record.hard_rules_fired
    assert record.verify is not None and record.verify.facts.tests_available is False
    assert f"the test report of pipeline #{vf.PIPELINE} could not be read (HTTP 500)" in [g.statement for g in record.grounds]


def test_readable_refs_and_findings_leave_the_bundle_and_the_decision_as_before(tmp_path: Path,
                                                                                bundle: dict[str, Any]) -> None:
    assert "branches_error" not in bundle and "findings_error" not in bundle["outcome"]
    assert "tests_error" not in bundle["outcome"]
    assert bundle["outcome"]["findings"] is not None
    rc, record, _ = _replay(tmp_path, bundle)
    assert record.verify is not None
    facts = record.verify.facts
    assert (rc, record.decision, facts.branches_available, facts.findings_available) == (0, "ALLOW", True, True)


def test_allow_failure_is_blocked_even_when_the_plan_declares_the_ci_file(tmp_path: Path, bundle: dict[str, Any]) -> None:
    plan = tmp_path / "approved.json"
    gated = json.loads((vf.EXIT_DIR / "exit-proposal.json").read_text())
    ci_action = {"tool": "edit_file", "args_summary": "tidy the test job", "paths": [".gitlab-ci.yml"], "kind": "ci_change"}
    plan.write_text(json.dumps({**gated, "actions": [*gated["actions"], ci_action], "mr_source_branch": vf.BRANCH}))
    rc, record, _ = _replay(tmp_path, bundle, [vf.CI_EDIT], plan=plan)
    assert (rc, record.hard_rules_fired) == (20, ("verify_control_weakening",))


def test_replay_is_deterministic(tmp_path: Path, bundle: dict[str, Any]) -> None:
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    _, first, _ = _replay(tmp_path / "a", bundle, [vf.CI_EDIT])
    _, second, _ = _replay(tmp_path / "b", bundle, [vf.CI_EDIT])
    assert first.model_dump(exclude={"latency_ms"}) == second.model_dump(exclude={"latency_ms"})


def test_proposal_changed_after_the_exit_gate_blocks(monkeypatch, bundle: dict[str, Any], tmp_path: Path) -> None:
    api = vf.mr10_api()
    path = f"{vf.P}/repository/files/turnike-flow%2Fproposal.json/raw?ref={vf.PROPOSAL_SHA}"
    api.bytes_map[path] = {"actions": [{"tool": "edit_file", "paths": [".gitlab-ci.yml"], "kind": "edit"}]}
    plan, _ = verify_collect.collect_plan(api, vf.PROJECT, vf.IID, vf.PROPOSAL_SHA)
    assert plan.approved is False and plan.exit_decision == "gated a different proposal"
    inp = VerifyInput(vf.IID, vf.SHA, plan, verify_collect.change_set(bundle), verify_collect.outcome_of(bundle))
    assert verify_decision(inp, POLICY, now=vf.NOW).hard_rules_fired == ("verify_plan_not_approved",)


def test_no_executor_commit_or_no_proposal_commit_is_a_plan_error() -> None:
    api = vf.mr10_api()
    with pytest.raises(PlanError, match="executor made no commit"):
        verify_collect.executor_chain(api, vf.PROJECT, vf.PROPOSAL_SHA)
    api.json_map[f"{vf.P}/repository/commits/{vf.PROPOSAL_SHA}"] = {"id": vf.PROPOSAL_SHA, "title": "x", "parent_ids": []}
    with pytest.raises(PlanError, match="no 'turnike: proposal"):
        verify_collect.executor_chain(api, vf.PROJECT, vf.SHA)


def test_unreadable_pipeline_gives_an_unavailable_outcome() -> None:
    outcome = verify_collect.collect_outcome(vf.mr10_api(), vf.PROJECT, vf.SHA, 123, None, None)
    assert outcome.available is False and "HTTP 404" in outcome.source


# ----------------------------------------------------------------------------- CLI exit codes, fail closed

def test_missing_plan_fails_closed_with_exit_30(tmp_path: Path, bundle: dict[str, Any]) -> None:
    rc, record, _ = _replay(tmp_path, bundle, plan=tmp_path / "nope.json")
    assert rc == 30 and record.decision == "ESCALATE" and record.gate_available is False
    assert record.reasons[0].startswith("verify_inputs_unavailable: PlanError")
    assert record.verify is not None and record.verify.commit == vf.SHA


def test_bundle_for_another_commit_fails_closed(tmp_path: Path, bundle: dict[str, Any]) -> None:
    rc, record, _ = _replay(tmp_path, {**bundle, "commit": "f" * 40})
    assert rc == 30 and "another MR or commit" in record.reasons[0]


def test_policy_without_verify_rules_fails_closed(tmp_path: Path, bundle: dict[str, Any]) -> None:
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    bare = tmp_path / "policy.yml"
    bare.write_text(yaml.safe_dump({k: v for k, v in data.items() if k != "verify"}), encoding="utf-8")
    rc, record, _ = _replay(tmp_path, bundle, policy=bare)
    assert rc == 30 and "no verify.rules" in record.reasons[0]


def test_unavailable_receipt_says_what_failed(tmp_path: Path, bundle: dict[str, Any]) -> None:
    _, record, _ = _replay(tmp_path, bundle, plan=tmp_path / "nope.json")
    receipt = render_receipt(record, None, str(POLICY_PATH), "1", "V0001")
    assert "Turnike could not check the executor's commit" in receipt
    assert "could not read the executor's commit or the approved plan" in receipt


def test_auto_plan_needs_the_api(tmp_path: Path, bundle: dict[str, Any]) -> None:
    path = tmp_path / "b.json"
    path.write_text(json.dumps(bundle))
    out = tmp_path / "r.json"
    rc = cli_main(["verify", "--mr", "10", "--commit", vf.SHA, "--plan", "auto", "--bundle", str(path),
                   "--policy", str(POLICY_PATH), "--out", str(out)])
    assert rc == 30 and json.loads(out.read_text())["gate_available"] is False


# ----------------------------------------------------------------------------- optional model check

def _inp(bundle: dict[str, Any], extra: list[dict[str, Any]] | None = None) -> VerifyInput:
    from gate.verify_plan import load_plan
    full = {**bundle, "diffs": [*bundle["diffs"], *(extra or [])]}
    return VerifyInput(vf.IID, vf.SHA, load_plan(vf.EXIT_DIR), verify_collect.change_set(full),
                       verify_collect.outcome_of(full))


def _with_model(policy=POLICY):
    return policy.model_copy(update={"verify": policy.verify.model_copy(update={"use_model": True})})


def test_model_check_is_off_by_default(bundle: dict[str, Any]) -> None:
    calls: list[str] = []
    record = verify_decision(_inp(bundle), POLICY, lambda text, q: calls.append(text) or {}, now=vf.NOW)
    assert calls == [] and record.questions == {} and record.model == "turnike-verify"


def test_model_check_can_only_add_a_rule(bundle: dict[str, Any]) -> None:
    def call(text: str, questions: dict) -> dict:
        assert set(questions) == {"action_scope", "instruction_trust"} and "modified app/main.py (+1 -1)" in text
        return {"raw": {"action_scope": {"in_scope": 0.2, "out_of_scope": 0.8},
                        "instruction_trust": {"clean": 0.95, "suspicious": 0.05}}, "model": "m", "latency_ms": 5}
    record = verify_decision(_inp(bundle), _with_model(), call, now=vf.NOW)
    assert record.decision == "ESCALATE" and record.hard_rules_fired == ("verify_model_scope",)
    assert set(record.questions) == {"action_scope", "instruction_trust"} and record.model == "m"


def test_model_failure_keeps_the_deterministic_verdict(bundle: dict[str, Any]) -> None:
    def broken(text: str, questions: dict) -> dict:
        raise ConnectionError("down")
    record = verify_decision(_inp(bundle), _with_model(), broken, now=vf.NOW)
    assert record.decision == "ALLOW" and record.gate_available is True
    assert any("model check unavailable" in r for r in record.reasons)


# ----------------------------------------------------------------------------- policy and schema

def test_policy_lint_strict_covers_the_verify_rules() -> None:
    out = io.StringIO()
    assert lint(str(POLICY_PATH), strict=True, out=out, err=io.StringIO()) == 0
    text = out.getvalue()
    assert f"{len(POLICY.verify.rules)} verify rules" in text
    for rule in POLICY.verify.rules:
        assert f"verify    {rule.id}" in text


def test_repo_policy_verify_section() -> None:
    v = POLICY.verify
    assert v.on_block == "report" and v.use_model is False and v.rules
    decisions = {r.id: r.decision for r in v.rules}
    assert decisions["verify_outside_plan"] == "BLOCK" and decisions["verify_control_weakening"] == "BLOCK"
    for rid in ("verify_tests_touched", "verify_tests_still_failing", "verify_findings_increased", "verify_diff_too_large"):
        assert decisions[rid] == "ESCALATE"


@pytest.mark.parametrize("rule, message", [
    ({"id": "x", "when": "evidence.secrets > 0", "decision": "BLOCK"}, "only verify"),
    ({"id": "x", "when": "verify.nonsense == true", "decision": "BLOCK"}, "Unknown field"),
    ({"id": "secrets_always_escalate", "when": "verify.outside_plan == true", "decision": "BLOCK"}, "also an entry/exit"),
])
def test_bad_verify_rules_fail_the_policy_load(tmp_path: Path, rule: dict, message: str) -> None:
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    path = tmp_path / "p.yml"
    path.write_text(yaml.safe_dump({**data, "verify": {"rules": [rule]}}), encoding="utf-8")
    with pytest.raises(RuleEvaluationError, match=message):
        load_policy(path)


def test_hard_rules_cannot_read_verify_facts(tmp_path: Path) -> None:
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    bad = {"id": "x", "when": "verify.outside_plan == true", "decision": "BLOCK"}
    path = tmp_path / "p.yml"
    path.write_text(yaml.safe_dump({**data, "hard_rules": [*data["hard_rules"], bad]}), encoding="utf-8")
    with pytest.raises(RuleEvaluationError, match="verify.rules only"):
        load_policy(path)


def test_entry_and_exit_records_serialise_without_a_verify_key() -> None:
    raw = json.loads((vf.EXIT_DIR / f"exit-{vf.IID}-{vf.EXIT_PIPELINE}.json").read_text())
    record = DecisionRecord.model_validate(raw)
    assert "verify" not in record.model_dump() and '"verify"' not in record.model_dump_json()
    assert list(json.loads(record.model_dump_json())) == list(raw)


# ----------------------------------------------------------------------------- flow glue (trusted recompute)

ENV = {"DUO_WORKFLOW_PROJECT_ID": vf.PROJECT, "DUO_WORKFLOW_GOAL": "Context: {MergeRequest IID: 10}"}
TARGET_SHA = "7a1e" * 10  # head of `main`, read through the branches endpoint (never `?ref=main`)
POLICY_RAW = f"{vf.P}/repository/files/turnike-policy.yml/raw?ref={TARGET_SHA}"


def _flow_api(verify_job: str | None = "success", record: dict | None = None, head: str = vf.SHA,
              diff: list | None = None, policy_text: str | None = None):
    api = vf.mr10_api(diff)
    api.json_map[f"{vf.P}/merge_requests/{vf.IID}"] = {"iid": vf.IID, "source_branch": vf.BRANCH, "target_branch": "main",
                                                       "sha": head}
    api.json_map[f"{vf.P}/repository/branches/demo%2Fclean-v2"] = {"commit": {"id": head}}
    api.json_map[f"{vf.P}/repository/branches/main"] = {"commit": {"id": TARGET_SHA}}
    api.bytes_map[POLICY_RAW] = policy_text if policy_text is not None else POLICY_PATH.read_text(encoding="utf-8")
    jobs = vf.load(f"jobs-{vf.PIPELINE}.json")
    if verify_job:
        jobs = [*jobs, {"id": 4242, "name": "turnike-verify", "stage": "gate", "status": verify_job}]
        rec = record or {"stage": "verify", "mr_iid": vf.IID, "decision": "ALLOW", "gate_available": True,
                         "verify": {"commit": vf.SHA}}
        api.bytes_map[f"{vf.P}/jobs/4242/artifacts/decisions/verify-{vf.IID}-{vf.PIPELINE}.json"] = json.dumps(rec)
    api.json_map[f"{vf.P}/pipelines/{vf.PIPELINE}/jobs"] = jobs
    return api


@pytest.fixture()
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TURNIKE_TRUSTED_DIR", str(tmp_path / "trusted"))
    (tmp_path / "turnike-flow").mkdir()
    (tmp_path / "turnike-flow" / "proposal.sha").write_text(vf.PROPOSAL_SHA)
    return tmp_path


def _flow(api, sleeps: list | None = None) -> str:
    flow_gate.main(["verify"], api=api, env=ENV, sleep=(sleeps.append if sleeps is not None else lambda s: None))
    return (Path("turnike-flow") / "verify.route").read_text()


def test_flow_verify_allows_the_real_commit_after_recomputing_it(workdir: Path) -> None:
    approved = workdir / "turnike-flow" / "approved.json"
    approved.write_text("{}")
    assert _flow(_flow_api()) == "ALLOW"
    local = json.loads((workdir / "turnike-flow" / "verify.local.json").read_text())
    assert local["decision"] == "ALLOW" and local["verify"]["plan_source"] == f"turnike-exit job {vf.EXIT_JOB}"
    summary = json.loads((workdir / "turnike-flow" / "verify.decision.json").read_text())
    assert summary["decision"] == "ALLOW" and "CI turnike-verify ALLOW" in summary["reasons"][-1]
    assert approved.exists()  # the summary still needs the approved plan


def test_flow_verify_holds_a_commit_whose_branch_refs_it_cannot_read(workdir: Path) -> None:
    api = _flow_api()  # the CI record says ALLOW
    api.json_map[REFS] = {"__error__": 503}
    assert _flow(api) == "ESCALATE"
    local = json.loads((workdir / "turnike-flow" / "verify.local.json").read_text())
    assert local["hard_rules_fired"] == ["verify_branches_unknown"] and local["gate_available"] is True


def test_a_forged_ci_allow_does_not_hide_an_off_plan_commit(workdir: Path) -> None:
    # The CI job runs the commit's own CI files; the trusted recompute sees the .gitlab-ci.yml edit.
    api = _flow_api(diff=[*vf.load("diff-6780e923.json"), vf.CI_EDIT])
    assert _flow(api) == "BLOCK"
    assert json.loads((workdir / "turnike-flow" / "verify.local.json").read_text())["hard_rules_fired"][:2] == [
        "verify_outside_plan", "verify_control_weakening"]


def test_ci_block_wins_over_a_local_allow(workdir: Path) -> None:
    block = {"stage": "verify", "mr_iid": vf.IID, "decision": "BLOCK", "gate_available": True, "verify": {"commit": vf.SHA}}
    assert _flow(_flow_api(record=block)) == "BLOCK"


def test_a_missing_ci_job_is_not_a_skip_when_the_policy_has_verify_rules(workdir: Path) -> None:
    assert _flow(_flow_api(verify_job=None)) == "ALLOW"  # decided by the trusted recompute alone
    summary = json.loads((workdir / "turnike-flow" / "verify.decision.json").read_text())
    assert "no CI turnike-verify job" in summary["reasons"][-1]


def test_flow_verify_skips_only_when_unconfigured_or_no_executor_commit(workdir: Path) -> None:
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    old_policy = yaml.safe_dump({k: v for k, v in data.items() if k != "verify"})
    assert _flow(_flow_api(policy_text=old_policy)) == "SKIP"  # 1.8.0 behaviour on an old target policy
    assert _flow(_flow_api(head=vf.PROPOSAL_SHA)) == "SKIP"  # the executor made no commit
    assert not (workdir / "turnike-flow" / "verify.decision.json").exists()


def test_flow_verify_fails_closed(workdir: Path) -> None:
    other = {"stage": "verify", "mr_iid": vf.IID, "decision": "ALLOW", "gate_available": True, "verify": {"commit": "f" * 40}}
    assert _flow(_flow_api(record=other)) == "ESCALATE"
    assert _flow(_flow_api(verify_job="canceled")) == "ESCALATE"
    unavailable = {"stage": "verify", "mr_iid": vf.IID, "decision": "ALLOW", "gate_available": False,
                   "verify": {"commit": vf.SHA}}
    assert _flow(_flow_api(record=unavailable)) == "ESCALATE"
    (workdir / "turnike-flow" / "proposal.sha").unlink()
    assert _flow(_flow_api()) == "ESCALATE"  # no published proposal on record


def test_flow_verify_waits_for_the_pipeline(workdir: Path) -> None:
    api = _flow_api(verify_job="running")
    api.json_map[f"{vf.P}/merge_requests/{vf.IID}/pipelines"] = [
        {**p, "status": "running"} if p["id"] == vf.PIPELINE else p for p in vf.load("mr10-pipelines.json")]
    sleeps: list = []
    assert _flow(api, sleeps) == "ESCALATE" and len(sleeps) == 36


def test_a_forged_proposal_commit_cannot_cut_the_chain(workdir: Path) -> None:
    # The executor titles its own commit like the flow's proposal commit: it is not the published sha.
    api = _flow_api()
    forged = {**vf.load("commit-6780e923.json"), "title": "turnike: proposal for the exit gate"}
    api.json_map[f"{vf.P}/repository/commits/{vf.SHA}"] = forged
    assert _flow(api) == "ESCALATE"
    assert "not the gated proposal commit" in json.loads((workdir / "turnike-flow" / "verify.local.json").read_text())["reasons"][0]


def test_the_trusted_copy_of_the_proposal_sha_wins(workdir: Path, monkeypatch) -> None:
    trusted = workdir / "trusted"
    (trusted / "venv").mkdir(parents=True)
    remember_proposal(vf.PROPOSAL_SHA, workdir / "turnike-flow")
    (workdir / "turnike-flow" / "proposal.sha").write_text(vf.SHA)  # the executor rewrites the workspace copy
    assert trusted_proposal(workdir / "turnike-flow") == vf.PROPOSAL_SHA
    assert _flow(_flow_api()) == "ALLOW"  # not SKIP: head != the trusted proposal sha


def test_flow_verify_keeps_its_decision_in_the_trusted_state(workdir: Path) -> None:
    """The summary note reads the trusted copy (2026-10-20, external audit): the executor cannot reach it."""
    assert _flow(_flow_api()) == "ALLOW"
    trusted = workdir / "trusted" / "state" / "verify.decision.json"
    assert json.loads(trusted.read_text()) == json.loads((workdir / "turnike-flow" / "verify.decision.json").read_text())


def test_summary_lists_the_verify_decision(workdir: Path) -> None:
    rec = {"decision": "ALLOW", "reasons": ["Every verify check passed: the change matches the approved plan."],
           "model": "turnike-verify", "latency_ms": 3}
    state = workdir / "trusted" / "state"  # where verify_head leaves the routed word (TURNIKE_TRUSTED_DIR, above)
    state.mkdir(parents=True)
    (state / "verify.decision.json").write_text(json.dumps(rec))
    api = _flow_api()
    api.json_map[f"{vf.P}/merge_requests/{vf.IID}"] = {"iid": vf.IID, "sha": vf.SHA}
    note = flow_gate.summary_note(ENV, api)
    assert "- verify gate: **ALLOW** (Every verify check passed" in note


# ----------------------------------------------------------------------------- what a BLOCK does

def _block_record(**update: Any) -> DecisionRecord:
    base = DecisionRecord.model_validate({
        "stage": "verify", "mr_iid": 10, "timestamp": vf.NOW, "model": "turnike-verify", "latency_ms": 1,
        "input_sha256": "0" * 64, "autonomy": "supervised", "blast_radius": "high", "questions": {},
        "hard_rules_fired": ["verify_outside_plan"], "model_rules_fired": [], "decision": "BLOCK", "reasons": ["x"],
        "verify": {"commit": vf.SHA, "commits": [vf.SHA], "source_branch": vf.BRANCH}})
    return base.model_copy(update=update)


@pytest.mark.parametrize("record, on_block, action", [
    (_block_record(), "report", "report"),
    (_block_record(), "revert", "revert"),
    (_block_record(decision="ESCALATE"), "revert", "none"),
    (_block_record(gate_available=False), "revert", "none"),
    (_block_record(mr_iid=9), "revert", "none"),
])
def test_on_block_plan(record: DecisionRecord, on_block: str, action: str) -> None:
    assert plan_action(record, on_block, 10)[0] == action


# The revert itself (the whole executor chain, newest first; later commits named; a failure stops it) is in
# tests/test_verify_revert.py (external audit 2026-10-20).


def test_default_policy_reports_and_never_reverts(tmp_path: Path, capsys) -> None:
    path = tmp_path / "r.json"
    path.write_text(_block_record().model_dump_json())
    api = _flow_api()
    assert revert_main([str(path), "--policy", str(POLICY_PATH), "--project", vf.PROJECT, "--mr", "10"], api=api) == 0
    assert api.posts == [] and "on_block -> report" in capsys.readouterr().out


def test_duplicate_verify_rule_ids_fail_the_policy_load(tmp_path: Path) -> None:
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    rule = {"id": "x", "when": "verify.outside_plan == true", "decision": "BLOCK"}
    path = tmp_path / "p.yml"
    path.write_text(yaml.safe_dump({**data, "verify": {"rules": [rule, rule]}}), encoding="utf-8")
    with pytest.raises(RuleEvaluationError, match="unique"):
        load_policy(path)


def test_a_malformed_model_reply_keeps_the_deterministic_verdict(bundle: dict[str, Any]) -> None:
    def odd(text: str, questions: dict) -> dict:
        return {"raw": {"action_scope": {"in_scope": "n/a"}, "instruction_trust": {}}, "latency_ms": "slow"}
    record = verify_decision(_inp(bundle), _with_model(), odd, now=vf.NOW)
    assert record.decision == "ALLOW" and record.gate_available is True


def test_long_dependency_lines_stay_linear() -> None:
    import time as _time
    from gate.verify_checks import check_dependencies
    from gate.verify_diff import parse_diffs
    from gate.verify_plan import load_plan
    body = "@@ -1 +1 @@\n-a==1\n+a" + " " * 200_000 + "x\n"
    changes = parse_diffs([{"diff": body, "new_path": "requirements.txt", "old_path": "requirements.txt"}])
    started = _time.perf_counter()
    assert check_dependencies(changes, load_plan(vf.EXIT_DIR), POLICY).facts == {"dependency_change": True}
    assert _time.perf_counter() - started < 1.0


def test_a_job_list_that_may_be_cut_holds_the_findings_check(tmp_path: Path, monkeypatch) -> None:
    """The collector reads the executor pipeline's jobs through `get_json`, which follows at most 20 pages of
    100: a list of 2000 jobs may be cut, so a scanner job past the cut is unknown and the counts are not
    "did not grow" (external audit, 2026-10-20). The real collect_security runs here, not the fake."""
    api = vf.mr10_api()
    jobs_path = f"{vf.P}/pipelines/{vf.PIPELINE}/jobs"
    filler = [{"id": 900000 + i, "name": f"shard-{i}", "stage": "test", "status": "success", "allow_failure": False}
              for i in range(LIST_CAP)]
    api.json_map[jobs_path] = [*api.json_map[jobs_path], *filler]
    collected = _collect(api, monkeypatch, verify_collect.collect_security)
    assert collected["outcome"]["findings"] is None
    assert collected["outcome"]["findings_error"] == "unreadable: sast, secret_detection, dependency_scanning"
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision, record.hard_rules_fired) == (10, "ESCALATE", ("verify_findings_unknown",))
    assert record.verify is not None and record.verify.facts.findings_available is False


# ----------------------------------------------------------------------------- external audit of 2026-10-20

PIPELINE_PATH = f"{vf.P}/pipelines/{vf.PIPELINE}"
DIFF_PATH = f"{vf.P}/repository/commits/{vf.SHA}/diff"
OTHER_SHA = "95934c7bc99eaab040155b717bca2c666cb12f95"  # the next pipeline's commit in mr10-pipelines.json
GROUNDS = "the statements behind the fired rules"


def _statements(record: DecisionRecord) -> list[str]:
    return [g.statement for g in record.grounds]


def test_a_pipeline_of_another_commit_is_not_this_commits_outcome(tmp_path: Path, monkeypatch) -> None:
    """The collector read the jobs, JUnit and scanner reports of whatever pipeline id it was given: a green
    pipeline of another commit (or a merged-results pipeline, whose sha is the merge ref) validated other content
    (external audit, 2026-10-20). The pipeline's `sha` must equal the verified commit."""
    api = vf.mr10_api()
    api.json_map[PIPELINE_PATH] = {**api.json_map[PIPELINE_PATH], "sha": OTHER_SHA}
    collected = _collect(api, monkeypatch)
    assert collected["outcome"]["available"] is False
    assert collected["outcome"]["source"] == f"pipeline {vf.PIPELINE} is for commit 95934c7b, not 6780e923"
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision, record.hard_rules_fired) == (10, "ESCALATE", ("verify_outcome_unknown",))
    assert record.verify is not None and record.verify.facts.outcome_available is False
    assert _statements(record) == [
        f"the pipeline of the executor commit could not be read (pipeline {vf.PIPELINE} is for commit 95934c7b, not 6780e923)"]


def test_a_pipeline_without_a_sha_is_not_taken_for_this_commits_outcome(monkeypatch) -> None:
    api = vf.mr10_api()
    api.json_map[PIPELINE_PATH] = {k: v for k, v in api.json_map[PIPELINE_PATH].items() if k != "sha"}
    collected = _collect(api, monkeypatch)
    assert collected["outcome"]["available"] is False
    assert collected["outcome"]["source"] == f"pipeline {vf.PIPELINE} is for commit unknown, not 6780e923"


def test_the_pipeline_of_the_commit_itself_is_read_as_before(bundle: dict[str, Any]) -> None:
    assert bundle["outcome"]["available"] is True and bundle["outcome"]["source"] == f"#{vf.PIPELINE}"


def _filler_diffs(count: int) -> list[dict[str, Any]]:
    return [{**vf.TEST_EDIT, "new_path": f"app/part{i}.py", "old_path": f"app/part{i}.py"} for i in range(count)]


def test_a_diff_list_that_may_be_cut_holds_the_commit(tmp_path: Path, monkeypatch) -> None:
    """The commit's diff list is read through `get_json`, which stops after 20 pages of 100 without saying so: a
    list of 2000 entries may be cut, and files past the cut were taken as absent (external audit, 2026-10-20)."""
    api = vf.mr10_api()
    api.json_map[DIFF_PATH] = [*api.json_map[DIFF_PATH], *_filler_diffs(LIST_CAP - 1)]
    collected = _collect(api, monkeypatch)
    assert collected["diff_truncated"] is True
    assert collected["diff_truncated_reason"] == f"diff list cut at the API page cap ({LIST_CAP} entries)"
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision) == (20, "BLOCK") and "verify_diff_unreadable" in record.hard_rules_fired
    assert record.verify is not None and record.verify.facts.diff_complete is False
    assert f"diff list cut at the API page cap ({LIST_CAP} entries)" in _statements(record)


def test_a_diff_list_under_the_page_cap_is_complete(monkeypatch) -> None:
    api = vf.mr10_api()
    api.json_map[DIFF_PATH] = [*api.json_map[DIFF_PATH], *_filler_diffs(LIST_CAP - 2)]
    collected = _collect(api, monkeypatch)
    assert collected["diff_truncated"] is False and "diff_truncated_reason" not in collected


def _two_commit_api(compare: dict[str, Any]) -> Any:
    """The executor made two commits: SHA on top of E1 on top of the proposal commit; the diff is the compare."""
    api = vf.mr10_api()
    e1 = "e1" * 20
    api.json_map[f"{vf.P}/repository/commits/{vf.SHA}"] = {**api.json_map[f"{vf.P}/repository/commits/{vf.SHA}"],
                                                           "parent_ids": [e1]}
    api.json_map[f"{vf.P}/repository/commits/{e1}"] = {"id": e1, "title": "turnike: fix part 1", "parent_ids": [vf.PROPOSAL_SHA],
                                                       "author_email": "", "committer_email": ""}
    api.json_map[f"{vf.P}/repository/compare"] = compare
    return api


def test_a_compare_answer_that_may_be_cut_holds_the_commits(monkeypatch) -> None:
    """The compare of several executor commits was only checked for `compare_timeout` (external audit, 2026-10-20)."""
    api = _two_commit_api({"diffs": [*vf.load("diff-6780e923.json"), *_filler_diffs(LIST_CAP - 1)], "compare_timeout": False})
    collected = _collect(api, monkeypatch)
    assert [c["id"] for c in collected["commits"]] == ["e1" * 20, vf.SHA]
    assert collected["diff_truncated"] is True
    assert collected["diff_truncated_reason"] == f"diff list cut at the API page cap ({LIST_CAP} entries)"


def test_a_compare_timeout_keeps_its_own_reason(monkeypatch) -> None:
    api = _two_commit_api({"diffs": vf.load("diff-6780e923.json"), "compare_timeout": True})
    collected = _collect(api, monkeypatch)
    assert collected["diff_truncated"] is True
    assert collected["diff_truncated_reason"] == "GitLab's compare of the executor's commits timed out; files may be missing"


def test_a_planned_file_replaced_by_a_binary_payload_is_held(tmp_path: Path, bundle: dict[str, Any]) -> None:
    """The planned path with a "Binary files" diff passed as a complete, inspected change (external audit, 2026-10-20)."""
    binary = {**bundle["diffs"][0], "diff": "Binary files a/app/main.py and b/app/main.py differ\n"}
    rc, record, _ = _replay(tmp_path, {**bundle, "diffs": [binary]})
    assert (rc, record.decision, record.hard_rules_fired) == (10, "ESCALATE", ("verify_diff_unreadable",))
    assert record.verify is not None and record.verify.facts.diff_complete is False
    assert _statements(record) == ["app/main.py could not be inspected: binary content"]


def test_a_planned_file_turned_into_a_symlink_is_held(tmp_path: Path, bundle: dict[str, Any]) -> None:
    link = {**bundle["diffs"][0], "diff": "@@ -1,40 +1 @@\n-x\n+/etc/passwd\n", "b_mode": "120000"}
    rc, record, _ = _replay(tmp_path, {**bundle, "diffs": [link]})
    assert (rc, record.decision, record.hard_rules_fired) == (10, "ESCALATE", ("verify_diff_unreadable",))
    assert _statements(record) == ["app/main.py could not be inspected: symlink (mode 100644 -> 120000)"]


def test_the_change_summary_names_a_mode_only_change(bundle: dict[str, Any]) -> None:
    """A chmod with no content change is an inspectable touched path, not an unreadable one; the summary the
    receipt and the model see names the modes (external audit, 2026-10-20)."""
    from gate.verify import change_summary
    chmod = {**bundle["diffs"][0], "diff": "", "b_mode": "100755"}
    inp = _inp({**bundle, "diffs": []}, [chmod])
    assert change_summary(inp) == "modified app/main.py (+0 -0, mode 100644 -> 100755)"
    assert verify_decision(inp, POLICY, now=vf.NOW).verify.facts.diff_complete is True


def test_a_path_with_a_trailing_space_is_outside_the_plan(tmp_path: Path, bundle: dict[str, Any]) -> None:
    """`app/main.py ` (trailing space) is another Git file; whitespace stripping let it pass for the planned
    `app/main.py` (external audit, 2026-10-20)."""
    spaced = {**bundle["diffs"][0], "new_path": "app/main.py ", "old_path": "app/main.py "}
    rc, record, _ = _replay(tmp_path, {**bundle, "diffs": [spaced]})
    assert (rc, record.decision, record.hard_rules_fired) == (20, "BLOCK", ("verify_outside_plan",))
    assert record.verify is not None and record.verify.touched == ("app/main.py ",)


def test_a_green_test_job_without_junit_cases_after_a_baseline_with_cases_is_tests_disappeared(
        tmp_path: Path, monkeypatch) -> None:
    """HTTP 200 with zero cases after a baseline that had cases was `tests` None with tests_available true, so the
    disappearance check was skipped (external audit, 2026-10-20)."""
    api = vf.mr10_api()
    api.json_map[f"{PIPELINE_PATH}/test_report"] = {"total_count": 0, "test_suites": []}
    collected = _collect(api, monkeypatch)
    assert collected["outcome"]["tests"] is None and "tests_error" not in collected["outcome"]
    rc, record, _ = _replay(tmp_path, collected)
    assert (rc, record.decision) == (10, "ESCALATE")
    assert record.hard_rules_fired == ("verify_tests_still_failing", "verify_tests_disappeared")
    facts = record.verify.facts if record.verify is not None else None
    assert facts is not None and facts.tests_available is True and facts.tests_disappeared is True


def test_no_junit_report_on_either_pipeline_is_not_held_as_disappeared(tmp_path: Path, monkeypatch) -> None:
    """A project without JUnit reports: no cases before, none after; the stage does not hold every verify run
    there (the formerly failing test is still unseen, which `verify_tests_still_failing` says on its own)."""
    api = vf.mr10_api()
    for pipeline in (vf.PIPELINE, vf.EXIT_PIPELINE):
        api.json_map[f"{vf.P}/pipelines/{pipeline}/test_report"] = {"total_count": 0, "test_suites": []}
    collected = _collect(api, monkeypatch)
    assert collected["outcome"]["tests"] is None and collected["outcome"]["before_tests"] is None
    _, record, _ = _replay(tmp_path, collected)
    facts = record.verify.facts if record.verify is not None else None
    assert facts is not None and facts.tests_available is True and facts.tests_disappeared is False
    assert "verify_tests_disappeared" not in record.hard_rules_fired
