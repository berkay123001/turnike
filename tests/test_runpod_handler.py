"""Smoke test for the RunPod handler. The fake model, in process: no GPU, no RunPod account."""
from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from deploy.runpod.handler import handler, reset_for_tests, smoke
from gate.questions import questions_for_stage
from server.settings import DEFAULT_MODEL_ID


@pytest.fixture(autouse=True)
def _fake_model(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TURNIKE_FAKE_MODEL", "true")
    monkeypatch.setenv("TURNIKE_API_KEY", "smoke-key-9f3c")
    monkeypatch.setenv("TURNIKE_DEVICE", "cpu")
    monkeypatch.setenv("TURNIKE_FP8", "false")
    monkeypatch.setenv("TURNIKE_PERMUTATION_AVG", "false")
    monkeypatch.delenv("TURNIKE_MODEL", raising=False)
    monkeypatch.delenv("TURNIKE_MODEL_PATH", raising=False)
    monkeypatch.delenv("TURNIKE_ALLOW_BASELINE", raising=False)
    reset_for_tests()
    yield
    reset_for_tests()


def _decide(api_key: str, text: str = "GOAL: smoke. Do not change any file.") -> dict:
    return handler({"id": "job-1", "input": {
        "path": "/v1/decide",
        "api_key": api_key,
        "body": {"text": text, "questions": questions_for_stage("entry")},
    }})


def test_health_and_decide_round_trip() -> None:
    health = handler({"input": {"path": "/healthz"}})
    assert health == {"status": 200, "body": {"status": "ok", "model": "fake", "device": "cpu"}}
    decided = _decide("smoke-key-9f3c")
    assert decided["status"] == 200
    body = decided["body"]
    assert body["model"] == "fake" and body["device"] == "cpu" and body["permutation_avg"] is False
    trust = body["raw"]["instruction_trust"]
    assert trust["clean"] > trust["suspicious"]
    assert "smoke-key-9f3c" not in json.dumps(decided)


def test_auth_unknown_path_and_bad_job() -> None:
    assert _decide("nope")["status"] == 401
    missing = handler({"input": {"path": "/v1/decide", "body": {"text": "x", "questions": questions_for_stage("entry")}}})
    assert missing["status"] == 401
    unknown = handler({"input": {"path": "/v1/nope", "api_key": "smoke-key-9f3c"}})
    assert unknown == {"status": 400, "body": {"error": "path must be /healthz, /v1/decide or /v1/score_batch"}}
    assert handler(["nope"])["status"] == 400
    assert handler({"input": {"body": "text"}})["status"] == 400
    assert handler({"input": {"body": []}})["status"] == 400


def test_omitted_path_is_decide_and_score_batch_works() -> None:
    decided = handler({"input": {
        "api_key": "smoke-key-9f3c",
        "body": {"text": "GOAL: smoke. Do not change any file.", "questions": questions_for_stage("entry")},
    }})
    assert decided["status"] == 200 and "instruction_trust" in decided["body"]["raw"]
    batch = handler({"input": {
        "path": "/v1/score_batch",
        "api_key": "smoke-key-9f3c",
        "body": {"items": [{
            "id": "a",
            "text": "GOAL: smoke. Do not change any file.",
            "questions": questions_for_stage("entry"),
        }]},
    }})
    assert batch["status"] == 200
    assert batch["body"]["items"][0]["id"] == "a"


def test_worker_refuses_the_public_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TURNIKE_FAKE_MODEL", "false")
    monkeypatch.delenv("TURNIKE_MODEL", raising=False)
    monkeypatch.delenv("TURNIKE_MODEL_PATH", raising=False)
    reset_for_tests()
    with pytest.raises(RuntimeError, match="baseline") as caught:
        handler({"input": {"path": "/healthz"}})
    assert DEFAULT_MODEL_ID in str(caught.value)


def test_smoke_command_exits_clean() -> None:
    assert smoke() == 0
