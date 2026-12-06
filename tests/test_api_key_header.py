"""The server reads the key from X-Turnike-Key or x-api-key (server/http_guard.py).

Reverse proxies and standard API gateways commonly expect x-api-key, so the gate client sends the key in both
headers and callers may authenticate with either.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from gate.client import TurnikeClient
from server.app import create_app
from server.energy import EnergySampler
from server.model import FakeKarar
from server.settings import Settings

BODY = {"text": "hello", "questions": {"instruction_trust": {"clean": "", "suspicious": ""}}}


def _client() -> TestClient:
    cfg = Settings(turnike_api_key="k1", turnike_api_keys=("k1", "k2"), turnike_device="cpu", turnike_model="x",
                   use_fake_model=True)
    return TestClient(create_app(settings=cfg, backend=FakeKarar(), energy_sampler=EnergySampler(power_reader=lambda: None)))


def test_either_header_is_accepted() -> None:
    c = _client()
    assert c.post("/v1/decide", json=BODY, headers={"X-Turnike-Key": "k1"}).status_code == 200
    assert c.post("/v1/decide", json=BODY, headers={"x-api-key": "k2"}).status_code == 200
    assert c.post("/v1/decide", json=BODY, headers={"X-Turnike-Key": "k1", "x-api-key": "k1"}).status_code == 200


def test_turnike_header_wins_and_bad_keys_are_refused() -> None:
    c = _client()
    assert c.post("/v1/decide", json=BODY, headers={"X-Turnike-Key": "wrong", "x-api-key": "k1"}).status_code == 401
    assert c.post("/v1/decide", json=BODY, headers={"x-api-key": "wrong"}).status_code == 401
    assert c.post("/v1/decide", json=BODY).status_code == 401


def test_gate_client_sends_both_headers() -> None:
    headers = TurnikeClient(endpoint="https://example.invalid", api_key="abc")._headers()
    assert headers["X-Turnike-Key"] == "abc" and headers["x-api-key"] == "abc"
