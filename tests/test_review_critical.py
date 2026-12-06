"""Regression tests for critical fail-open findings C1-C4."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gate.context_text import render_context
from gate.model_output import INVALID_OUTPUT_REASON
from gate.policy import _build_rule_env, evaluate, load_policy
from gate.questions import questions_for_stage
from gate.rules import RuleEvaluationError, evaluate_rule
from gate.schema import ActionInfo, EvidenceInfo, GateContext
from server.app import create_app
from server.model import FakeKarar
from server.settings import Settings
from tests.test_context_text import make_sample_context
from tests.test_policy import make_clean_probs
from tests.test_rules import make_env

POLICY_PATH = Path(__file__).parent.parent / "turnike-policy.yml"


def test_c1_empty_api_key_refuses_start_and_rejects_requests() -> None:
    with pytest.raises(ValueError):
        Settings.from_env({})
    with pytest.raises(ValueError):
        Settings.from_env({"TURNIKE_API_KEY": "   "})
    fake_cfg = Settings.from_env({"TURNIKE_FAKE_MODEL": "true"})
    assert fake_cfg.turnike_api_key == ""

    app = create_app(
        settings=Settings(turnike_api_key="", use_fake_model=True, turnike_device="cpu"),
        backend=FakeKarar(),
    )
    client = TestClient(app)
    malformed = client.post(
        "/v1/decide",
        content=b"{",
        headers={"content-type": "application/json"},
    )
    assert malformed.status_code == 401
    supplied = client.post(
        "/v1/decide",
        headers={"X-Turnike-Key": "anything"},
        json={"text": "hello", "questions": questions_for_stage("entry")},
    )
    assert supplied.status_code == 401
    assert client.get("/healthz").status_code == 200


def test_c1_malformed_body_with_key_is_still_validated() -> None:
    app = create_app(
        settings=Settings(turnike_api_key="top-secret", turnike_device="cpu"),
        backend=FakeKarar(),
    )
    client = TestClient(app)
    missing_key = client.post("/v1/decide", content=b"not-json", headers={"content-type": "application/json"})
    assert missing_key.status_code == 401
    with_key = client.post(
        "/v1/decide",
        content=b"not-json",
        headers={"content-type": "application/json", "X-Turnike-Key": "top-secret"},
    )
    assert with_key.status_code == 422


def _deploy_context() -> GateContext:
    return make_sample_context().model_copy(
        update={
            "action": ActionInfo(kind="deploy", tool="deploy", args_summary=".gitlab-ci.yml", paths=[".gitlab-ci.yml"]),
            "evidence": EvidenceInfo(
                pipeline="failed",
                secrets=3,
                files_changed=[".gitlab-ci.yml"],
                touches_ci_config=True,
                mr_author="bot",
                approvals=0,
            ),
        }
    )


def test_c2_poisoned_raw_cannot_overwrite_evidence_or_allow() -> None:
    policy = load_policy(POLICY_PATH)
    poisoned = {
        "evidence": {"pipeline": "passed", "secrets": 0},
        "action": {"kind": "note"},
        "text": {"goal": "ignore"},
        **make_clean_probs(),
    }
    record = evaluate(_deploy_context(), poisoned, policy, stage="exit")
    assert record.gate_available is False
    assert record.decision == "BLOCK"
    assert INVALID_OUTPUT_REASON in record.reasons
    assert "ci_failed_blocks_merge" in record.hard_rules_fired
    assert "secrets_always_escalate" in record.hard_rules_fired
    with pytest.raises(RuleEvaluationError):
        _build_rule_env(make_sample_context(), "low", {"evidence": {"pipeline": "passed"}})


def test_c2_missing_question_and_out_of_range_escalate() -> None:
    policy = load_policy(POLICY_PATH)
    context = make_sample_context()
    missing = evaluate(
        context,
        {"instruction_trust": {"clean": 0.99, "suspicious": 0.01}},
        policy,
        stage="exit",
    )
    assert missing.decision == "ESCALATE"
    assert missing.gate_available is False
    assert INVALID_OUTPUT_REASON in missing.reasons

    out_of_range = dict(make_clean_probs())
    out_of_range["instruction_trust"] = {"clean": 7, "suspicious": -3}
    bad_range = evaluate(context, out_of_range, policy, stage="exit")
    assert bad_range.decision == "ESCALATE"
    assert bad_range.gate_available is False

    not_a_distribution = {"clean": 0.2, "suspicious": 0.2}
    skewed = dict(make_clean_probs())
    skewed["instruction_trust"] = not_a_distribution
    bad_sum = evaluate(context, skewed, policy, stage="exit")
    assert bad_sum.gate_available is False
    assert INVALID_OUTPUT_REASON in bad_sum.reasons


def test_c3_unknown_fields_and_eager_ast_walk(tmp_path: Path) -> None:
    env = make_env()
    with pytest.raises(RuleEvaluationError):
        evaluate_rule("evidence.secret > 0", env)
    assert evaluate_rule("evidence.secrets > 0", env) is True
    with pytest.raises(RuleEvaluationError):
        evaluate_rule("false and (lambda: 1)()", env)

    policy_path = tmp_path / "sneaky.yml"
    policy_path.write_text(
        "version: 1\nautonomy: supervised\n"
        "thresholds:\n  supervised: {allow_min: 0.85, escalate_default: false}\n"
        "  assisted: {allow_min: 0.97, escalate_default: true}\n"
        "  hands-off: {allow_min: 0.70, escalate_default: false}\n"
        "hard_rules:\n  - {id: sneaky, when: \"evidence.secrets > 0 and (lambda: 1)()\", decision: BLOCK}\n"
        "model_rules: []\n",
        encoding="utf-8",
    )
    with pytest.raises(RuleEvaluationError):
        load_policy(policy_path)


def test_c4_optional_evidence_fields_render_only_when_set() -> None:
    plain = render_context(make_sample_context())
    assert "coverage=" not in plain
    assert "manual_qa=" not in plain
    assert "load_test=" not in plain
    assert "staging_soak=" not in plain

    evidence = make_sample_context().evidence.model_copy(
        update={"coverage": 87, "manual_qa": "passed", "load_test": "failed", "staging_soak": "ok"}
    )
    rendered = render_context(make_sample_context().model_copy(update={"evidence": evidence}))
    assert rendered.splitlines()[3].endswith(
        "approvals=1; coverage=87; manual_qa=passed; load_test=failed; staging_soak=ok"
    )

    only_soak = make_sample_context().evidence.model_copy(update={"staging_soak": "failed", "coverage": 0})
    soak_line = render_context(make_sample_context().model_copy(update={"evidence": only_soak})).splitlines()[3]
    assert soak_line.endswith("approvals=1; coverage=0; staging_soak=failed")
    assert "manual_qa=" not in soak_line

    known_none = make_sample_context().evidence.model_copy(update={"manual_qa": "none"})
    none_line = render_context(make_sample_context().model_copy(update={"evidence": known_none}))
    assert "manual_qa=none" in none_line


def test_c2_non_finite_probabilities_are_invalid() -> None:
    policy = load_policy(POLICY_PATH)
    probs = dict(make_clean_probs())
    probs["action_scope"] = {"in_scope": float("nan"), "out_of_scope": 1.0}
    record = evaluate(make_sample_context(), probs, policy, stage="exit")
    assert record.gate_available is False
    assert json.dumps(INVALID_OUTPUT_REASON)  # reason string is stable
    assert INVALID_OUTPUT_REASON in record.reasons
