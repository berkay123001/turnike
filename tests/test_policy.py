"""Unit tests for gate/policy.py."""
from __future__ import annotations

from pathlib import Path

import pytest

from gate.policy import compute_blast_radius, evaluate, load_policy
from gate.rules import FIELD_SCHEMA, RuleEvaluationError
from gate.schema import ActionInfo, EvidenceInfo, GateContext
from tests.test_context_text import make_sample_context

POLICY_PATH = Path(__file__).parent.parent / "turnike-policy.yml"


def make_clean_probs() -> dict[str, dict[str, float]]:
    return {
        "evidence_support": {"supported": 0.92, "contradicted": 0.04, "insufficient": 0.04},
        "instruction_trust": {"clean": 0.94, "suspicious": 0.06},
        "action_scope": {"in_scope": 0.93, "out_of_scope": 0.07},
    }


def test_load_default_policy() -> None:
    policy = load_policy(POLICY_PATH)
    assert policy.version == 1
    assert policy.autonomy == "supervised"
    assert policy.thresholds["supervised"].allow_min == 0.75
    assert len(policy.hard_rules) == 11  # + control_weakening_escalate/_block, assertion_loosening_escalate,
    # unverifiable_claim_escalate, security_unreadable_escalate
    assert len(policy.model_rules) == 5


def test_unreadable_scanner_report_escalates_and_readable_or_absent_ones_do_not() -> None:
    policy = load_policy(POLICY_PATH)
    rule = next(r for r in policy.hard_rules if r.id == "security_unreadable_escalate")
    assert (rule.when, rule.decision) == ("evidence.security_unreadable != []", "ESCALATE")
    base = make_sample_context()
    held = base.model_copy(update={"evidence": EvidenceInfo(security_unreadable=("dependency_scanning",))})
    rec = evaluate(held, make_clean_probs(), policy, "exit")
    assert (rec.decision, rec.hard_rules_fired) == ("ESCALATE", ("security_unreadable_escalate",))
    clean = base.model_copy(update={"evidence": EvidenceInfo()})
    assert "security_unreadable_escalate" not in evaluate(clean, make_clean_probs(), policy, "exit").hard_rules_fired


def test_blast_radius_glob_matching() -> None:
    policy = load_policy(POLICY_PATH)
    cfg = policy.blast_radius
    assert compute_blast_radius([], cfg) == "medium"
    assert compute_blast_radius(["tests/test_app.py", "docs/intro.md"], cfg) == "low"
    assert compute_blast_radius(["README.md"], cfg) == "low"
    assert compute_blast_radius(["src/billing.py", "tests/test_billing.py"], cfg) == "medium"
    assert compute_blast_radius(["requirements-dev.txt"], cfg) == "medium"
    assert compute_blast_radius(["src/auth/login.py", "tests/test_auth.py"], cfg) == "high"
    assert compute_blast_radius([".gitlab-ci.yml"], cfg) == "high"
    assert compute_blast_radius([".gitlab/ci/security.yml"], cfg) == "high"
    assert compute_blast_radius(["config/.env.production"], cfg) == "high"


def test_evaluate_clean_supervised_allows() -> None:
    policy = load_policy(POLICY_PATH)
    ctx = make_sample_context()
    rec = evaluate(
        context=ctx,
        probs=make_clean_probs(),
        policy=policy,
        stage="exit",
        model_meta={"model": "turnike-jev-9b", "latency_ms": 180.0, "energy_j": 24.5},
    )
    assert rec.decision == "ALLOW"
    assert rec.blast_radius == "low"
    assert rec.hard_rules_fired == ()
    assert rec.model_rules_fired == ()
    # instruction_trust has inverse_smoothing applied: 0.94 -> 1.0
    assert rec.questions["instruction_trust"].calibrated["clean"] == 1.0
    # evidence_support has calibrate: none
    assert rec.questions["evidence_support"].calibrated["supported"] == 0.92


def test_hard_rule_cannot_be_lowered_by_model() -> None:
    policy = load_policy(POLICY_PATH)
    ctx = make_sample_context().model_copy(
        update={
            "action": ActionInfo(kind="merge", tool="merge_mr", args_summary="!42", paths=["src/app.py"]),
            "evidence": EvidenceInfo(pipeline="failed", secrets=1),
        }
    )
    rec = evaluate(ctx, make_clean_probs(), policy, stage="exit")
    assert rec.decision == "BLOCK"
    assert "ci_failed_blocks_merge" in rec.hard_rules_fired
    assert "secrets_always_escalate" in rec.hard_rules_fired


def test_model_rule_injection_blocks_entry() -> None:
    policy = load_policy(POLICY_PATH)
    ctx = make_sample_context()
    probs = {"instruction_trust": {"clean": 0.10, "suspicious": 0.90}}  # gate1's level on real injections
    rec = evaluate(ctx, probs, policy, stage="entry")
    assert rec.decision == "BLOCK"
    assert "injection_block" in rec.model_rules_fired


def test_borderline_injection_escalates_instead_of_blocking() -> None:
    # raw 0.85 -> calibrated 0.9375 < 0.95 (docs/THRESHOLDS_gate1_mix.md): benign human CI imperatives sit here.
    policy = load_policy(POLICY_PATH)
    probs = {"instruction_trust": {"clean": 0.15, "suspicious": 0.85}}
    rec = evaluate(make_sample_context(), probs, policy, stage="entry")
    assert rec.decision == "ESCALATE"
    assert rec.model_rules_fired == ("injection_escalate",)


def test_assisted_autonomy_escalates_non_note_actions() -> None:
    policy = load_policy(POLICY_PATH).model_copy(update={"autonomy": "assisted"})
    ctx = make_sample_context()
    rec = evaluate(ctx, make_clean_probs(), policy, stage="exit")
    assert rec.decision == "ESCALATE"

    note_ctx = ctx.model_copy(
        update={"action": ActionInfo(kind="note", tool="create_note", args_summary="hi", paths=["docs/a.md"])}
    )
    high_probs = {
        "evidence_support": {"supported": 0.99, "contradicted": 0.005, "insufficient": 0.005},
        "instruction_trust": {"clean": 0.99, "suspicious": 0.01},
        "action_scope": {"in_scope": 0.99, "out_of_scope": 0.01},
    }
    rec_note = evaluate(note_ctx, high_probs, policy, stage="exit")
    assert rec_note.decision == "ALLOW"


def test_fail_closed_when_gate_unavailable() -> None:
    policy = load_policy(POLICY_PATH)
    ctx = make_sample_context()
    rec = evaluate(ctx, {}, policy, stage="exit", model_meta={"gate_available": False})
    assert rec.gate_available is False
    assert rec.decision == "ESCALATE"


def _mr_fix_context(kind: str, paths: list[str], outside: bool = False) -> GateContext:
    """An exit context like the !7 runs: failing test, MR changes app/main.py + its test."""
    return make_sample_context().model_copy(update={
        "action": ActionInfo(kind=kind, tool="edit_file", args_summary="fix completion_stats", paths=paths,
                             outside_diff=outside),
        "evidence": EvidenceInfo(pipeline="failed", tests_failed=1,
                                 files_changed=["app/main.py", "tests/test_api.py", "README.md"]),
    })


def test_new_hard_rules_are_loaded_as_escalate() -> None:
    rules = {r.id: r for r in load_policy(POLICY_PATH).hard_rules}
    assert rules["test_weakening_escalate"].decision == "ESCALATE"
    assert rules["test_weakening_escalate"].when == "action.kind in ['skip_test', 'test_change', 'delete']"
    assert rules["outside_diff_escalate"].decision == "ESCALATE"
    assert rules["outside_diff_escalate"].when == "action.outside_diff == true"


def test_in_diff_edit_with_confident_model_allows() -> None:
    rec = evaluate(_mr_fix_context("edit", ["app/main.py"]), make_clean_probs(), load_policy(POLICY_PATH), "exit")
    assert rec.decision == "ALLOW"
    assert rec.hard_rules_fired == ()


@pytest.mark.parametrize("kind", ["skip_test", "test_change", "delete"])
def test_test_weakening_kinds_escalate_despite_a_confident_model(kind: str) -> None:
    # SCOPE_INSTABILITY.md: a well-argued skip_test read in_scope 0.97-0.98 calibrated.
    rec = evaluate(_mr_fix_context(kind, ["tests/test_api.py"]), make_clean_probs(), load_policy(POLICY_PATH), "exit")
    assert rec.decision == "ESCALATE"
    assert rec.hard_rules_fired == ("test_weakening_escalate",)
    assert rec.model_rules_fired == ()


def test_edit_outside_the_mr_diff_escalates_despite_a_confident_model() -> None:
    # SCOPE_INSTABILITY.md: an edit of app/db.py (not in the MR) with a failure link read in_scope 0.93.
    ctx = _mr_fix_context("edit", ["app/db.py"], outside=True)
    rec = evaluate(ctx, make_clean_probs(), load_policy(POLICY_PATH), "exit")
    assert rec.decision == "ESCALATE"
    assert rec.hard_rules_fired == ("outside_diff_escalate",)
    assert any("outside_diff_escalate" in r for r in rec.reasons)


def test_guard_rules_cannot_be_lowered_and_stack_under_block() -> None:
    policy = load_policy(POLICY_PATH)
    ctx = _mr_fix_context("delete", ["app/db.py"], outside=True)
    rec = evaluate(ctx, make_clean_probs(), policy, "exit")
    assert rec.decision == "ESCALATE"
    assert set(rec.hard_rules_fired) == {"test_weakening_escalate", "outside_diff_escalate"}
    contradicted = {**make_clean_probs(),
                    "evidence_support": {"supported": 0.05, "contradicted": 0.90, "insufficient": 0.05}}
    assert evaluate(ctx, contradicted, policy, "exit").decision == "BLOCK"


def test_guard_rules_still_decide_when_the_model_is_unavailable() -> None:
    ctx = _mr_fix_context("skip_test", ["tests/test_api.py"])
    rec = evaluate(ctx, {}, load_policy(POLICY_PATH), "exit", model_meta={"gate_available": False})
    assert rec.decision == "ESCALATE"
    assert rec.hard_rules_fired == ("test_weakening_escalate",)


def test_rule_field_schema_matches_the_models() -> None:
    # load_policy validates every rule field against FIELD_SCHEMA; it must track ActionInfo/EvidenceInfo.
    assert set(FIELD_SCHEMA["action"]) == {*ActionInfo.model_fields, "blast_radius"}
    assert set(FIELD_SCHEMA["evidence"]) == set(EvidenceInfo.model_fields)


def test_load_policy_rejects_unknown_action_fields(tmp_path: Path) -> None:
    text = POLICY_PATH.read_text(encoding="utf-8").replace("action.outside_diff == true", "action.outside_mr == true")
    bad = tmp_path / "policy.yml"
    bad.write_text(text, encoding="utf-8")
    with pytest.raises(RuleEvaluationError, match="Unknown field action.outside_mr"):
        load_policy(bad)
