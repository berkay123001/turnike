"""Built-in fail-closed rules (gate/builtin_rules.py): a policy copy that predates an "unreadable" fact must still
hold the commit. Field check of 2026-10-20: the policy copies of finsight, inkscape and client-go lacked
security_unreadable_escalate and the three verify_*_unknown rules, so an unreadable scanner report or test report
would have read as a clean answer there."""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import yaml

import gate.verify_collect as verify_collect
from gate.builtin_rules import BUILTIN_RULES, fact_of, missing_builtins
from gate.ground_rules import deterministic_grounds
from gate.policy import evaluate, load_policy
from gate.policy_lint import lint
from gate.rules import FIELD_SCHEMA, validate_rule_expression
from gate.schema import EvidenceInfo, PolicyFile
from gate.verify import VerifyInput, verify_decision
from gate.verify_plan import load_plan
from tests import verify_fakes as vf
from tests.test_context_text import make_sample_context
from tests.test_policy import make_clean_probs

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "turnike-policy.yml"
FIELD_COPY_LACKED = ("security_unreadable_escalate", "verify_branches_unknown", "verify_findings_unknown",
                     "verify_tests_unknown")


def _without(tmp_path: Path, ids: tuple[str, ...], rename: dict[str, dict[str, Any]] | None = None) -> Path:
    """Our policy with these rule ids dropped (and optionally some rewritten), written like a project copy."""
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    edits = rename or {}

    def keep(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**r, **edits.get(r["id"], {})} for r in rules if r["id"] not in ids]

    copy = {**data, "hard_rules": keep(data["hard_rules"]),
            "verify": {**data["verify"], "rules": keep(data["verify"]["rules"])}}
    path = tmp_path / "turnike-policy.yml"
    path.write_text(yaml.safe_dump(copy, sort_keys=False), encoding="utf-8")
    return path


def _old_copy(tmp_path: Path) -> PolicyFile:
    return load_policy(_without(tmp_path, FIELD_COPY_LACKED))


def test_every_builtin_is_a_valid_rule_on_a_known_fact() -> None:
    for rule in BUILTIN_RULES:
        validate_rule_expression(rule.when)
        namespace, field = fact_of(rule).split(".")
        assert field in FIELD_SCHEMA[namespace], rule.id
        assert rule.decision == "ESCALATE" and not rule.title and not rule.reason


def test_the_shipped_policy_reads_every_builtin_fact_itself() -> None:
    assert missing_builtins(load_policy(POLICY_PATH)) == ()


def test_an_old_copy_lacks_exactly_the_four_field_rules(tmp_path: Path) -> None:
    assert missing_builtins(_old_copy(tmp_path)) == FIELD_COPY_LACKED


def test_an_unreadable_scanner_report_is_held_under_an_old_copy(tmp_path: Path) -> None:
    old = _old_copy(tmp_path)
    held = make_sample_context().model_copy(update={"evidence": EvidenceInfo(security_unreadable=("sast",))})
    record = evaluate(held, make_clean_probs(), old, "exit")
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", ("security_unreadable_escalate",))
    assert record.reasons[0].startswith("Gate rule 'security_unreadable_escalate' fired (ESCALATE)")
    assert "built-in" in record.reasons[0]
    explanation = record.explanations[0]
    assert (explanation.name, explanation.decision, explanation.source) == ("security_unreadable_escalate", "ESCALATE", "catalog")
    assert explanation.headline == "A security scanner ran, but the gate could not read its report."
    grounds = deterministic_grounds(held, record, old)
    assert [g.statement for g in grounds] == ["sast could not be read; its findings are unknown, not zero"]


def test_a_readable_or_absent_report_fires_no_builtin_under_an_old_copy(tmp_path: Path) -> None:
    clean = make_sample_context().model_copy(update={"evidence": EvidenceInfo()})
    record = evaluate(clean, make_clean_probs(), _old_copy(tmp_path), "exit")
    assert "security_unreadable_escalate" not in record.hard_rules_fired and record.decision == "ALLOW"


def test_a_policy_reading_the_fact_under_its_own_id_keeps_its_rule(tmp_path: Path) -> None:
    own = load_policy(_without(tmp_path, (), {"security_unreadable_escalate": {"id": "scanner_unread_block",
                                                                              "decision": "BLOCK"}}))
    assert missing_builtins(own) == ()
    held = make_sample_context().model_copy(update={"evidence": EvidenceInfo(security_unreadable=("sast",))})
    record = evaluate(held, make_clean_probs(), own, "exit")
    assert (record.decision, record.hard_rules_fired) == ("BLOCK", ("scanner_unread_block",))


def test_the_shipped_policy_fires_its_own_rule_once_not_the_builtin_too() -> None:
    held = make_sample_context().model_copy(update={"evidence": EvidenceInfo(security_unreadable=("sast",))})
    record = evaluate(held, make_clean_probs(), load_policy(POLICY_PATH), "exit")
    assert record.hard_rules_fired == ("security_unreadable_escalate",)
    assert record.reasons[0].startswith("Hard rule") and record.explanations[0].source == "policy"


def _verify_input(monkeypatch: Any, api: Any) -> VerifyInput:
    monkeypatch.setattr(verify_collect, "collect_security", vf.fake_security)
    collected, _ = verify_collect.collect_bundle(api, vf.PROJECT, vf.IID, vf.SHA, vf.BRANCH, vf.PIPELINE, vf.VERIFY_JOB)
    return VerifyInput(vf.IID, vf.SHA, load_plan(vf.EXIT_DIR), verify_collect.change_set(collected),
                       verify_collect.outcome_of(collected))


def test_an_unreadable_test_report_is_held_at_verify_under_an_old_copy(tmp_path: Path, monkeypatch: Any) -> None:
    api = vf.mr10_api()
    api.json_map[f"{vf.P}/pipelines/{vf.PIPELINE}/test_report"] = {"__error__": 500}
    record = verify_decision(_verify_input(monkeypatch, api), _old_copy(tmp_path), now=vf.NOW)
    assert record.decision == "ESCALATE" and "verify_tests_unknown" in record.hard_rules_fired
    reason = next(r for r in record.reasons if "verify_tests_unknown" in r)
    assert reason.startswith("Gate rule 'verify_tests_unknown' fired (ESCALATE)") and "built-in" in reason
    explanation = next(e for e in record.explanations if e.name == "verify_tests_unknown")
    assert (explanation.kind, explanation.decision, explanation.source) == ("verify", "ESCALATE", "catalog")
    assert explanation.headline == "Turnike could not read the test report of this commit."
    assert f"the test report of pipeline #{vf.PIPELINE} could not be read (HTTP 500)" in [g.statement for g in record.grounds]


def test_unreadable_branch_refs_are_held_at_verify_under_an_old_copy(tmp_path: Path, monkeypatch: Any) -> None:
    api = vf.mr10_api()
    api.json_map[f"{vf.P}/repository/commits/{vf.SHA}/refs"] = {"__error__": 500}
    record = verify_decision(_verify_input(monkeypatch, api), _old_copy(tmp_path), now=vf.NOW)
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", ("verify_branches_unknown",))
    assert [g.statement for g in record.grounds] == ["the branch refs of commit 6780e923 could not be read (HTTP 500)"]


def test_a_readable_commit_passes_verify_under_an_old_copy_as_before(tmp_path: Path, monkeypatch: Any) -> None:
    record = verify_decision(_verify_input(monkeypatch, vf.mr10_api()), _old_copy(tmp_path), now=vf.NOW)
    assert (record.decision, record.hard_rules_fired) == ("ALLOW", ())


def test_policy_lint_names_the_builtins_a_copy_lacks(tmp_path: Path) -> None:
    out = io.StringIO()
    assert lint(str(_without(tmp_path, FIELD_COPY_LACKED)), strict=False, out=out, err=io.StringIO()) == 0
    line = next(l for l in out.getvalue().splitlines() if "built-in" in l)
    assert line.endswith(", ".join(FIELD_COPY_LACKED)) and "4 built-in" in line
    ours = io.StringIO()
    lint(str(POLICY_PATH), strict=True, out=ours, err=io.StringIO())
    assert "built-in" not in ours.getvalue()


# ----------------------------------------------------------------------------- review of 2026-10-20

def test_every_builtin_has_catalog_text() -> None:
    from gate.explain import RULE_CATALOG
    for rule in BUILTIN_RULES:
        assert RULE_CATALOG[rule.id]["short"] and RULE_CATALOG[rule.id]["todo"], rule.id


def test_a_narrowed_policy_rule_does_not_switch_the_builtin_off(tmp_path: Path) -> None:
    """A rule that mentions the fact but is narrowed by another condition covers nothing when it does not fire."""
    narrowed = load_policy(_without(tmp_path, (), {"security_unreadable_escalate": {
        "id": "scanner_unread_high_blast",
        "when": "evidence.security_unreadable != [] and action.blast_radius == 'high'"}}))
    assert missing_builtins(narrowed) == ()  # lint sees a rule reading the fact ...
    held = make_sample_context().model_copy(update={"evidence": EvidenceInfo(security_unreadable=("sast",))})
    record = evaluate(held, make_clean_probs(), narrowed, "exit")  # ... but the gate still holds the low-blast edit
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", ("security_unreadable_escalate",))
    assert record.reasons[0].startswith("Gate rule 'security_unreadable_escalate'") and "built-in" in record.reasons[0]


def test_a_policy_rule_reusing_a_builtin_id_for_another_fact_is_rejected(tmp_path: Path) -> None:
    import pytest
    from gate.rules import RuleEvaluationError
    with pytest.raises(RuleEvaluationError, match="reuses a built-in rule id"):
        load_policy(_without(tmp_path, (), {"security_unreadable_escalate": {"when": "evidence.tests_failed > 0"}}))
    with pytest.raises(RuleEvaluationError, match="verify.tests_available"):
        load_policy(_without(tmp_path, (), {"verify_tests_unknown": {"when": "verify.tests_touched == true"}}))


def test_the_hold_names_the_unreadable_report_even_when_the_model_is_down(tmp_path: Path) -> None:
    held = make_sample_context().model_copy(update={"evidence": EvidenceInfo(security_unreadable=("sast",))})
    record = evaluate(held, {}, _old_copy(tmp_path), "exit", {"gate_available": False})
    assert record.decision == "ESCALATE" and record.gate_available is False
    assert record.hard_rules_fired == ("security_unreadable_escalate",)
    assert any(r.startswith("Gate rule 'security_unreadable_escalate'") for r in record.reasons)


def test_the_entry_stage_holds_an_unreadable_report_under_an_old_copy_too(tmp_path: Path) -> None:
    held = make_sample_context().model_copy(update={"evidence": EvidenceInfo(security_unreadable=("sast",))})
    record = evaluate(held, make_clean_probs(), _old_copy(tmp_path), "entry")
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", ("security_unreadable_escalate",))
    assert record.explanations[0].advice[1].startswith("Retry that job, then mention the flow again")


def test_unreadable_findings_are_held_at_verify_under_an_old_copy(tmp_path: Path, monkeypatch: Any) -> None:
    from gate.gitlab_api import GitLabError

    def unreadable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise GitLabError("graphql: HTTP 403", 403)
    monkeypatch.setattr(verify_collect, "collect_security", unreadable)
    collected, _ = verify_collect.collect_bundle(vf.mr10_api(), vf.PROJECT, vf.IID, vf.SHA, vf.BRANCH, vf.PIPELINE,
                                                 vf.VERIFY_JOB)
    inp = VerifyInput(vf.IID, vf.SHA, load_plan(vf.EXIT_DIR), verify_collect.change_set(collected),
                      verify_collect.outcome_of(collected))
    record = verify_decision(inp, _old_copy(tmp_path), now=vf.NOW)
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", ("verify_findings_unknown",))
    assert [g.statement for g in record.grounds] == [
        f"the security findings of pipeline #{vf.PIPELINE} could not be read (HTTP 403)"]


def test_explaining_a_builtin_id_without_a_policy_assumes_no_decision() -> None:
    from gate.explain import explain_rule
    explanation = explain_rule("verify_tests_unknown", "verify", None)
    assert (explanation.decision, explanation.source, explanation.when) == (None, "catalog", "")
    assert explanation.headline == "Turnike could not read the test report of this commit."


def test_strict_lint_still_passes_a_copy_that_lacks_builtins(tmp_path: Path) -> None:
    """Missing built-ins are information, not an error: the gate adds them. Pinned so a change is deliberate."""
    assert lint(str(_without(tmp_path, FIELD_COPY_LACKED)), strict=True, out=io.StringIO(), err=io.StringIO()) == 0


# ----------------------------------------------------------------------------- Codex audit of 2026-10-20

def test_a_builtin_id_with_another_when_or_an_allow_decision_is_rejected(tmp_path: Path) -> None:
    """Same id => same `when` and a holding decision, so a policy rule of that id can never disagree with the
    built-in on whether it fired (receipts and grounds look rules up by id)."""
    import pytest
    from gate.rules import RuleEvaluationError
    with pytest.raises(RuleEvaluationError, match="reuses a built-in rule id"):
        load_policy(_without(tmp_path, (), {"security_unreadable_escalate": {
            "when": "evidence.security_unreadable != [] and action.blast_radius == 'high'"}}))
    with pytest.raises(RuleEvaluationError, match="reuses a built-in rule id"):
        load_policy(_without(tmp_path, (), {"verify_tests_unknown": {"decision": "ALLOW"}}))
    raised = load_policy(_without(tmp_path, (), {"verify_tests_unknown": {"decision": "BLOCK"}}))
    assert next(r for r in raised.verify.rules if r.id == "verify_tests_unknown").decision == "BLOCK"


def test_duplicate_hard_rule_ids_are_rejected(tmp_path: Path) -> None:
    import pytest
    import yaml
    from gate.rules import RuleEvaluationError
    data = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    twin = {"id": "security_unreadable_escalate", "when": "evidence.tests_failed < 0", "decision": "ALLOW"}
    path = tmp_path / "dup.yml"
    path.write_text(yaml.safe_dump({**data, "hard_rules": [*data["hard_rules"], twin]}, sort_keys=False), encoding="utf-8")
    with pytest.raises(RuleEvaluationError, match="ids must be unique"):
        load_policy(path)


def test_the_reserved_gate_outcome_id_is_rejected(tmp_path: Path) -> None:
    import pytest
    from gate.rules import RuleEvaluationError
    with pytest.raises(RuleEvaluationError, match="built-in gate outcome"):
        load_policy(_without(tmp_path, (), {"ci_config_change_escalate": {"id": "scan_budget_exceeded"}}))


def test_a_model_rule_holding_on_the_fact_covers_the_builtin_only_while_the_model_answers(tmp_path: Path) -> None:
    import yaml
    data = yaml.safe_load(_without(tmp_path, FIELD_COPY_LACKED).read_text(encoding="utf-8"))
    model_rule = {"id": "scanner_unread_model", "when": "evidence.security_unreadable != []", "decision": "BLOCK"}
    path = tmp_path / "model.yml"
    path.write_text(yaml.safe_dump({**data, "model_rules": [*data["model_rules"], model_rule]}, sort_keys=False), encoding="utf-8")
    policy = load_policy(path)
    held = make_sample_context().model_copy(update={"evidence": EvidenceInfo(security_unreadable=("sast",))})
    answered = evaluate(held, make_clean_probs(), policy, "exit")
    assert (answered.decision, answered.hard_rules_fired, answered.model_rules_fired) == ("BLOCK", (), ("scanner_unread_model",))
    down = evaluate(held, {}, policy, "exit", {"gate_available": False})
    assert (down.decision, down.hard_rules_fired, down.model_rules_fired) == ("ESCALATE", ("security_unreadable_escalate",), ())


# ----------------------------------------------------------------------------- external audit of 2026-10-20

def _red_lint(api: Any, allow_failure: bool = False) -> Any:
    """The executor commit's pipeline with a failed `lint` job next to the green `test` job."""
    jobs = api.json_map[f"{vf.P}/pipelines/{vf.PIPELINE}/jobs"]
    api.json_map[f"{vf.P}/pipelines/{vf.PIPELINE}/jobs"] = [
        *jobs, {"id": 1, "name": "lint", "stage": "test", "status": "failed", "allow_failure": allow_failure}]
    return api


def test_a_failed_pipeline_beyond_the_test_jobs_is_held_by_the_shipped_policy(monkeypatch: Any) -> None:
    """A green `test` next to a red `lint` was an ALLOW: only `verify_test_job_failed` read the pipeline."""
    record = verify_decision(_verify_input(monkeypatch, _red_lint(vf.mr10_api())), load_policy(POLICY_PATH), now=vf.NOW)
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", ("verify_pipeline_failed",))
    assert record.verify.facts.pipeline == "failed" and record.verify.facts.test_job_failed is False
    assert record.reasons[0].startswith("Verify rule 'verify_pipeline_failed' fired (ESCALATE): verify.pipeline == 'failed'")
    explanation = record.explanations[0]
    assert (explanation.source, explanation.headline) == ("policy", "The pipeline failed after the change.")


def test_a_failed_pipeline_is_held_under_a_copy_lacking_the_rule(tmp_path: Path, monkeypatch: Any) -> None:
    old = load_policy(_without(tmp_path, ("verify_pipeline_failed",)))
    assert missing_builtins(old) == ("verify_pipeline_failed",)
    record = verify_decision(_verify_input(monkeypatch, _red_lint(vf.mr10_api())), old, now=vf.NOW)
    assert (record.decision, record.hard_rules_fired) == ("ESCALATE", ("verify_pipeline_failed",))
    assert record.reasons[0].startswith("Gate rule 'verify_pipeline_failed' fired (ESCALATE)") and "built-in" in record.reasons[0]
    explanation = record.explanations[0]
    assert (explanation.kind, explanation.decision, explanation.source) == ("verify", "ESCALATE", "catalog")
    assert explanation.headline == "The pipeline failed after the change."


def test_a_job_allowed_to_fail_does_not_fail_the_pipeline(monkeypatch: Any) -> None:
    record = verify_decision(_verify_input(monkeypatch, _red_lint(vf.mr10_api(), allow_failure=True)),
                             load_policy(POLICY_PATH), now=vf.NOW)
    assert (record.decision, record.verify.facts.pipeline) == ("ALLOW", "passed")


def test_the_pipeline_fact_takes_exactly_the_collectors_values() -> None:
    """The rule reads `failed` only: `passed`, `running` and `none` are the other values the collector derives
    (gate/verify_collect.py `_jobs_outcome`, gate/verify_outcome.py); a canceled job never reaches the fact."""
    from gate.verify_outcome import Outcome, outcome_checks
    from gate.verify_plan import load_plan
    plan = load_plan(vf.EXIT_DIR)
    assert outcome_checks(None, plan, ("test",)).facts["pipeline"] == "none"
    for status in ("passed", "failed", "running"):
        facts = outcome_checks(Outcome(available=True, source="#1", pipeline=status, jobs={"test": "success"}),
                               plan, ("test",)).facts
        assert facts["pipeline"] == status
    rule = next(r for r in BUILTIN_RULES if r.id == "verify_pipeline_failed")
    assert rule.when == "verify.pipeline == 'failed'"
    assert next(r for r in load_policy(POLICY_PATH).verify.rules if r.id == rule.id).when == rule.when


def test_the_branch_moved_outcome_id_is_reserved(tmp_path: Path) -> None:
    """`verify_branch_moved` is added by the gate after the verdict (gate/flow_verify.py): never a policy rule."""
    import pytest
    from gate.rules import RuleEvaluationError
    with pytest.raises(RuleEvaluationError, match="built-in gate outcome"):
        load_policy(_without(tmp_path, (), {"verify_other_branch": {"id": "verify_branch_moved"}}))
