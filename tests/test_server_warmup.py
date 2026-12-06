"""TURNIKE_WARMUP: one inference before the app is served (server/app.py `_warm_up`).

On a cold FP8 GPU instance the first /v1/decide can spend ~43 s compiling torchao FP8 kernels, exceeding the
gate client's 3 x 15 s budget, so readiness probes wait until warm-up finishes. Off by default: the local server
and the tests start as before.
"""
from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from server.app import WARMUP_TEXT, create_app
from server.energy import EnergySampler
from server.model import FakeKarar, karar_key
from server.settings import Settings


def _settings(**overrides: Any) -> Settings:
    base = dict(turnike_api_key="k", turnike_device="cpu", turnike_model="x", use_fake_model=True)
    return Settings(**{**base, **overrides})


def test_from_env_reads_the_flag_and_defaults_to_off() -> None:
    assert Settings.from_env({"TURNIKE_API_KEY": "k"}).warmup is False
    assert Settings.from_env({"TURNIKE_API_KEY": "k", "TURNIKE_WARMUP": "true"}).warmup is True
    assert Settings.from_env({"TURNIKE_API_KEY": "k", "TURNIKE_WARMUP": "0"}).warmup is False


def test_warmup_runs_one_inference_before_any_request() -> None:
    fake = FakeKarar()
    create_app(settings=_settings(warmup=True), backend=fake, energy_sampler=EnergySampler(power_reader=lambda: None))
    assert fake.calls  # one inference; with permutation averaging on, the backend sees both option orders
    assert all(text == WARMUP_TEXT for text, _ in fake.calls)
    assert all(set(questions) == {karar_key("instruction_trust")} for _, questions in fake.calls)


def test_warmup_off_makes_no_call() -> None:
    fake = FakeKarar()
    create_app(settings=_settings(), backend=fake, energy_sampler=EnergySampler(power_reader=lambda: None))
    assert fake.calls == []


class _Broken(FakeKarar):
    def sor(self, text: str, questions: dict[str, Any]) -> dict[str, dict[str, float]]:
        raise RuntimeError("no kernels today")


def test_failed_warmup_still_serves() -> None:
    app = create_app(settings=_settings(warmup=True), backend=_Broken(),
                     energy_sampler=EnergySampler(power_reader=lambda: None))
    assert TestClient(app).get("/health").json()["status"] == "ok"
