"""Unit tests for gate/client.py."""
from __future__ import annotations

import httpx
import pytest
from gate.client import GateUnavailable, TurnikeClient
from gate.questions import questions_for_stage


def test_client_decide_success_and_headers() -> None:
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(
            200,
            json={
                "model": "turnike-jev-9b",
                "device": "cuda",
                "latency_ms": 175.2,
                "energy_j": 21.4,
                "raw": {"instruction_trust": {"clean": 0.95, "suspicious": 0.05}},
                "permutation_avg": True,
            },
        )

    transport = httpx.MockTransport(handler)
    client = TurnikeClient("https://turnike.example.com", api_key="sec-123", transport=transport)
    res = client.decide("sample text", questions_for_stage("entry"), permutation_avg=True)
    assert res["model"] == "turnike-jev-9b"
    assert res["raw"]["instruction_trust"]["clean"] == 0.95
    assert seen_headers.get("x-turnike-key") == "sec-123"


def test_client_retries_on_500_then_succeeds() -> None:
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(503, text="warming up")
        return httpx.Response(
            200,
            json={
                "model": "turnike-jev-9b",
                "device": "cuda",
                "latency_ms": 180.0,
                "energy_j": None,
                "raw": {"instruction_trust": {"clean": 0.90, "suspicious": 0.10}},
                "permutation_avg": True,
            },
        )

    client = TurnikeClient("http://localhost:8000", retries=2, transport=httpx.MockTransport(handler))
    res = client.decide("text", questions_for_stage("entry"))
    assert attempts == 3
    assert res["raw"]["instruction_trust"]["clean"] == 0.90


def test_client_raises_gate_unavailable_on_401_or_exhausted_retries() -> None:
    def handler_401(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Unauthorized")

    client_401 = TurnikeClient("http://localhost:8000", retries=2, transport=httpx.MockTransport(handler_401))
    with pytest.raises(GateUnavailable, match="HTTP 401"):
        client_401.decide("text", questions_for_stage("entry"))

    def handler_500(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal error")

    client_500 = TurnikeClient("http://localhost:8000", retries=1, transport=httpx.MockTransport(handler_500))
    with pytest.raises(GateUnavailable):
        client_500.decide("text", questions_for_stage("entry"))


# ----------------------------------------------------------------------------- external audit 2026-10-20

def _answer(**extra: object) -> dict[str, object]:
    return {"model": "turnike-9b-gate5-fp8", "device": "cuda", "latency_ms": 1.0, "energy_j": None,
            "raw": {"instruction_trust": {"clean": 0.9, "suspicious": 0.1}}, "permutation_avg": False, **extra}


def test_a_cut_prompt_is_unavailable_not_a_decision() -> None:
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json=_answer(truncated=True)))
    client = TurnikeClient("http://127.0.0.1:8000", retries=0, transport=transport)
    with pytest.raises(GateUnavailable, match="input cut by the server"):
        client.decide("text", questions_for_stage("entry"))


def test_a_cut_batch_item_is_unavailable() -> None:
    body = {"model": "turnike-9b-gate5-fp8", "device": "cuda", "permutation_avg": False, "n": 2, "latency_ms": 2.0,
            "energy_j": None, "partial": False,
            "items": [{"id": "a", "raw": {}, "latency_ms": 1.0, "truncated": False},
                      {"id": "b", "raw": {}, "latency_ms": 1.0, "truncated": True}]}
    client = TurnikeClient("http://127.0.0.1:8000", retries=0, transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=body)))
    with pytest.raises(GateUnavailable, match=r"items b"):
        client.score_batch([{"id": "a", "text": "t", "questions": {}}])


def test_another_model_than_the_expected_one_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, json=_answer(model="public-baseline-9b")))
    accepting = TurnikeClient("http://127.0.0.1:8000", retries=0, transport=transport)
    assert accepting.decide("text", questions_for_stage("entry"))["model"] == "public-baseline-9b"  # nothing expected
    strict = TurnikeClient("http://127.0.0.1:8000", retries=0, transport=transport, expected_model="turnike-9b-gate5-fp8")
    with pytest.raises(GateUnavailable, match="model mismatch"):
        strict.decide("text", questions_for_stage("entry"))
    monkeypatch.setenv("TURNIKE_EXPECTED_MODEL", "turnike-9b-gate5-fp8")
    from_env = TurnikeClient("http://127.0.0.1:8000", retries=0, transport=transport)
    assert from_env.expected_model == "turnike-9b-gate5-fp8"
    matching = TurnikeClient("http://127.0.0.1:8000", retries=0, transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=_answer())))
    assert matching.decide("text", questions_for_stage("entry"))["model"] == "turnike-9b-gate5-fp8"


def test_client_waits_out_a_429_then_succeeds() -> None:
    """A spent rate window (429) is retried after RATE_LIMIT_WAIT_S per attempt, not raised like another 4xx."""
    from gate.client import RATE_LIMIT_WAIT_S
    calls = {"n": 0}
    waits: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(429, json={"detail": "Rate limit exceeded"})
        return httpx.Response(200, json=_answer())

    client = TurnikeClient("http://127.0.0.1:8000", retries=2, transport=httpx.MockTransport(handler), sleeper=waits.append)
    assert client.decide("text", questions_for_stage("entry"))["model"] == _answer()["model"]
    assert calls["n"] == 3 and waits == [RATE_LIMIT_WAIT_S, 2 * RATE_LIMIT_WAIT_S]


def test_client_gives_up_on_a_429_after_its_retries() -> None:
    waits: list[float] = []
    client = TurnikeClient("http://127.0.0.1:8000", retries=1, sleeper=waits.append,
                           transport=httpx.MockTransport(lambda _r: httpx.Response(429, json={"detail": "Rate limit exceeded"})))
    with pytest.raises(GateUnavailable, match="HTTP 429"):
        client.score_batch([{"id": "a", "text": "t", "questions": questions_for_stage("entry")}])
    assert len(waits) == 1
