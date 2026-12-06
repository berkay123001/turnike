"""Security review 2026-10-15, server side: M2 lock fairness, M3 keys and budgets, L1 deny-by-default
auth, L3 batch schema caps, L4 NVML initialised once."""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from gate.questions import questions_for_stage
from server import energy
from server.app import create_app
from server.energy import EnergySampler
from server.fair_lock import PriorityLock
from server.model import DecisionModelAdapter, FakeKarar
from server.settings import BATCH_HARD_MAX_ITEMS, Settings

TRUST = {"instruction_trust": questions_for_stage("entry")["instruction_trust"]}


# ----------------------------------------------------------------------------- M2

class _SlowKarar(FakeKarar):
    def __init__(self, started: threading.Event, at: int) -> None:
        super().__init__()
        self.order: list[str] = []
        self._started, self._at = started, at

    def sor(self, text, questions):  # type: ignore[override]
        self.order = [*self.order, text]
        if len(self.order) == self._at:
            self._started.set()
        time.sleep(0.01)
        return super().sor(text, questions)


def test_waiting_decide_runs_right_after_the_batch_item_in_progress() -> None:
    started = threading.Event()
    backend = _SlowKarar(started, at=3)
    adapter = DecisionModelAdapter(backend, model_name="fake", device="cpu")
    items = [(f"item {i}", TRUST) for i in range(30)]
    batch = threading.Thread(target=adapter.predict_batch, args=(items, False, lambda fn: (fn(), 1.0, None)))
    batch.start()
    assert started.wait(5)
    adapter.predict("decide", TRUST, permutation_avg=False)
    batch.join(10)
    position = backend.order.index("decide")
    assert position <= 4, backend.order[:8]  # items 1..3 ran, item 3 (maybe 4) in progress, then decide
    assert len(backend.order) == 31


def test_priority_lock_serves_priority_first_and_in_order() -> None:
    lock = PriorityLock()
    lock.acquire()
    order: list[str] = []

    def take(name: str, priority: bool) -> None:
        with lock.hold(priority):
            order.append(name)
    threads = [threading.Thread(target=take, args=("normal", False))]
    threads[0].start()
    time.sleep(0.05)
    for name in ("p1", "p2"):
        threads.append(threading.Thread(target=take, args=(name, True)))
        threads[-1].start()
        time.sleep(0.05)
    lock.release()
    for t in threads:
        t.join(5)
    assert order == ["p1", "p2", "normal"] and not lock.locked()
    with pytest.raises(RuntimeError):
        lock.release()


# ----------------------------------------------------------------------------- M3, L1, L3

def _client(**overrides: object) -> TestClient:
    cfg = Settings(turnike_model="fake", turnike_api_key="ci-key", turnike_device="cpu",
                   turnike_permutation_avg=False, **overrides)  # type: ignore[arg-type]
    return TestClient(create_app(settings=cfg, backend=FakeKarar("fake"),
                                 energy_sampler=EnergySampler(power_reader=lambda: None)))


def test_settings_accept_a_key_list_and_keep_the_single_key() -> None:
    cfg = Settings.from_env({"TURNIKE_API_KEY": "a", "TURNIKE_API_KEYS": "b, c a"})
    assert cfg.turnike_api_key == "a" and cfg.accepted_keys() == ("a", "b", "c")
    only_list = Settings.from_env({"TURNIKE_API_KEYS": "x,y"})
    assert only_list.accepted_keys() == ("x", "y")
    assert Settings.from_env({"TURNIKE_API_KEY": "a"}).accepted_keys() == ("a",)
    with pytest.raises(ValueError):
        Settings.from_env({"TURNIKE_API_KEYS": " , "})
    assert Settings(turnike_api_key="z").accepted_keys() == ("z",)


def test_each_key_has_its_own_budget_and_decide_has_a_reserve() -> None:
    client = _client(turnike_api_keys=("ci-key", "eval-key"), rate_limit_max=2, decide_reserved=3)
    ci, ev = {"X-Turnike-Key": "ci-key"}, {"X-Turnike-Key": "eval-key"}
    batch = {"items": [{"id": "a", "text": "t", "questions": TRUST}]}
    assert [client.post("/v1/score_batch", headers=ci, json=batch).status_code for _ in range(3)] == [200, 200, 429]
    decide = {"text": "fix", "questions": TRUST}
    # the CI key's shared budget is spent by batches; its decides still pass from the reserve (3), then fall back
    assert [client.post("/v1/decide", headers=ci, json=decide).status_code for _ in range(4)] == [200, 200, 200, 429]
    assert client.post("/v1/score_batch", headers=ev, json=batch).status_code == 200  # own budget
    assert client.post("/v1/decide", headers={"X-Turnike-Key": "nope"}, json=decide).status_code == 401


def test_deny_by_default_only_healthz_is_open() -> None:
    client = _client()
    assert client.get("/healthz").status_code == 200
    for path in ("/docs", "/anything", "/v1/experimental/pointer", "/v1/decide"):
        assert client.post(path, json={}).status_code == 401
    assert client.get("/nope", headers={"X-Turnike-Key": "ci-key"}).status_code == 404


def test_batch_schema_caps_items_and_questions() -> None:
    client = _client()
    key = {"X-Turnike-Key": "ci-key"}
    huge = {"items": [{"id": f"u{i}", "text": "t", "questions": TRUST} for i in range(BATCH_HARD_MAX_ITEMS + 1)]}
    assert client.post("/v1/score_batch", headers=key, json=huge).status_code in (413, 422)
    empty_q = {"items": [{"id": "a", "text": "t", "questions": {}}]}
    assert client.post("/v1/score_batch", headers=key, json=empty_q).status_code == 422
    with pytest.raises(ValueError):
        Settings.from_env({"TURNIKE_API_KEY": "k", "TURNIKE_BATCH_MAX_ITEMS": str(BATCH_HARD_MAX_ITEMS + 1),
                           "TURNIKE_BATCH_ITEM_RATE": "100000"})


# ----------------------------------------------------------------------------- L4

def test_nvml_is_initialised_once_and_the_handle_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"init": 0, "handle": 0}

    def init() -> None:
        calls["init"] += 1

    def handle(index: int) -> str:
        calls["handle"] += 1
        return f"h{index}"
    fake = SimpleNamespace(nvmlInit=init, nvmlDeviceGetHandleByIndex=handle, nvmlDeviceGetPowerUsage=lambda h: 150000)
    monkeypatch.setitem(sys.modules, "pynvml", fake)
    monkeypatch.setattr(energy, "_HANDLES", {})
    assert [energy.read_gpu_power_watts() for _ in range(3)] == [150.0, 150.0, 150.0]
    assert calls == {"init": 1, "handle": 1}


def test_nvml_failure_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"init": 0}

    def init() -> None:
        calls["init"] += 1
        raise RuntimeError("no driver")
    monkeypatch.setitem(sys.modules, "pynvml", SimpleNamespace(nvmlInit=init))
    monkeypatch.setattr(energy, "_HANDLES", {})
    assert energy.read_gpu_power_watts() is None and energy.read_gpu_power_watts() is None
    assert calls["init"] == 1
