"""The server sends Karar the training-time keys and full question form; settings pick the model."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from gate.questions import QUESTION_OPTIONS, QUESTION_TEXTS, questions_for_stage
from server.model import DecisionModelAdapter, FakeKarar
from server.settings import DEFAULT_MODEL_ID, DEFAULT_MODEL_NAME, Settings, resolve_model

ROOT = Path(__file__).resolve().parent.parent
PUBLISHED_KARAR_SHA256 = "7cf8c251ee3322403af9302850e16cf4641a4373c8ba7dd82f3004fbd544dc61"


def test_keys_and_full_form_sent_to_karar() -> None:
    fake = FakeKarar()
    out = DecisionModelAdapter(fake, model_name="x", device="cpu").predict(
        "text", questions_for_stage("exit"), permutation_avg=True)
    forward, reverse = fake.calls[0][1], fake.calls[1][1]
    assert list(forward) == ["tg_evidence_support", "tg_instruction_trust", "tg_action_scope"]
    for qid in ("evidence_support", "instruction_trust", "action_scope"):
        sent = forward[f"tg_{qid}"]
        assert sent == {"type": "choice", "instructions": QUESTION_TEXTS[qid], "criteria": dict(QUESTION_OPTIONS[qid])}
        assert list(reverse[f"tg_{qid}"]["criteria"]) == list(reversed(QUESTION_OPTIONS[qid]))
    assert set(out) == {"evidence_support", "instruction_trust", "action_scope"}
    assert set(out["evidence_support"]) == set(QUESTION_OPTIONS["evidence_support"])


def test_entry_stage_sends_one_key() -> None:
    fake = FakeKarar()
    out = DecisionModelAdapter(fake).predict("AI agent: push", questions_for_stage("entry"), permutation_avg=False)
    assert list(fake.calls[0][1]) == ["tg_instruction_trust"] and len(fake.calls) == 1
    assert out["instruction_trust"]["suspicious"] > 0.5


def test_keys_are_valid_karar_field_names() -> None:
    tree = ast.parse((ROOT / "server" / "karar.py").read_text(encoding="utf-8"))
    pattern = next(node.value.args[0].value for node in ast.walk(tree)
                   if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "ALAN_ADI")
    import re
    assert all(re.fullmatch(pattern, f"tg_{qid}") for qid in QUESTION_TEXTS)


def test_server_karar_is_the_published_file() -> None:
    data = (ROOT / "server" / "karar.py").read_bytes()
    assert hashlib.sha256(data).hexdigest() == PUBLISHED_KARAR_SHA256


def test_model_resolution(tmp_path: Path) -> None:
    local = tmp_path / "turnike-9b-gate5-fp8"
    local.mkdir()
    assert resolve_model({"TURNIKE_MODEL_PATH": str(local)}) == (str(local), DEFAULT_MODEL_NAME)
    assert resolve_model({"TURNIKE_MODEL_PATH": str(tmp_path / "missing")}) == (DEFAULT_MODEL_ID, DEFAULT_MODEL_ID)
    assert resolve_model({}) == (DEFAULT_MODEL_ID, DEFAULT_MODEL_ID)
    assert resolve_model({"TURNIKE_MODEL": "org/other", "TURNIKE_MODEL_PATH": str(local)}) == ("org/other", "org/other")
    cfg = Settings.from_env({"TURNIKE_API_KEY": "k", "TURNIKE_MODEL_PATH": str(local)})
    assert cfg.turnike_model == str(local) and cfg.turnike_model_name == DEFAULT_MODEL_NAME
    rollback = tmp_path / "turnike-9b-gate1-fp8"
    rollback.mkdir()
    env = {"TURNIKE_MODEL_PATH": str(rollback), "TURNIKE_MODEL_NAME": "turnike-9b-gate1-fp8"}
    assert resolve_model(env) == (str(rollback), "turnike-9b-gate1-fp8")
