"""Unit tests for the safe AST rule evaluator in gate/rules.py."""
from __future__ import annotations

import pytest
from gate.rules import RuleEvaluationError, evaluate_rule


def make_env() -> dict:
    return {
        "evidence": {
            "pipeline": "failed",
            "secrets": 1,
            "touches_ci_config": True,
            "mr_author": "bot",
            "approvals": 0,
            "sast": {"critical": 2, "high": 0},
        },
        "action": {
            "kind": "merge",
            "blast_radius": "high",
            "paths": [".gitlab-ci.yml"],
        },
        "text": {
            "goal": "Fix CI pipeline",
        },
        "instruction_trust": {
            "clean": 0.12,
            "suspicious": 0.88,
        },
    }


def test_hard_and_model_rule_expressions() -> None:
    env = make_env()
    assert evaluate_rule("evidence.pipeline == 'failed' and action.kind in ['merge', 'deploy']", env) is True
    assert evaluate_rule("evidence.secrets > 0", env) is True
    assert evaluate_rule("evidence.touches_ci_config == true and evidence.mr_author == 'bot'", env) is True
    assert evaluate_rule("action.blast_radius == 'high' and evidence.approvals == 0", env) is True
    assert evaluate_rule("instruction_trust.suspicious >= 0.80", env) is True
    assert evaluate_rule("evidence.sast.critical >= 1 and action.kind != 'note'", env) is True
    assert evaluate_rule("action.kind not in ['note', 'test']", env) is True
    assert evaluate_rule("action.kind not-in ['note', 'test']", env) is True
    assert evaluate_rule("not (evidence.secrets == 0)", env) is True


def test_missing_question_namespace_evaluates_false_safely() -> None:
    env = make_env()
    # evidence_support is not in env during entry stage
    assert evaluate_rule("evidence_support.contradicted >= 0.85", env) is False
    assert (
        evaluate_rule("evidence_support.contradicted >= 0.50 or evidence_support.insufficient >= 0.50", env)
        is False
    )


def test_unsafe_constructs_rejected() -> None:
    env = make_env()
    with pytest.raises(RuleEvaluationError):
        evaluate_rule("__import__('os').system('id')", env)
    with pytest.raises(RuleEvaluationError):
        evaluate_rule("evidence.__class__ == 'dict'", env)
    with pytest.raises(RuleEvaluationError):
        evaluate_rule("unknown_ns.field == 1", env)
    with pytest.raises(RuleEvaluationError):
        evaluate_rule("bare_var == 1", env)
    with pytest.raises(RuleEvaluationError):
        evaluate_rule("", env)
    with pytest.raises(RuleEvaluationError):
        evaluate_rule("evidence.pipeline == 'failed' and", env)
