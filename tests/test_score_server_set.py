"""scripts/score_server_set.py: score a VM-format eval set through /v1/score_batch and compare two preds files."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gate.client import TurnikeClient  # noqa: E402
from scripts import score_server_set as sss  # noqa: E402

IT = {"instruction_trust": {"question": "q?", "options": {"clean": "c", "suspicious": "s"}}}


def _rows(n: int) -> list[dict[str, Any]]:
    return [{"id": f"r{i}#w0", "text": f"text {i}", "questions": IT, "labels": {"instruction_trust": "clean"}}
            for i in range(n)]


def _client(calls: list[list[str]]) -> TurnikeClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/score_batch"
        assert request.headers["X-Turnike-Key"] == "k"
        body = json.loads(request.content)
        assert body["permutation_avg"] is False
        calls.append([it["id"] for it in body["items"]])
        assert all(it["questions"] == {"instruction_trust": {"clean": "c", "suspicious": "s"}} for it in body["items"])
        items = [{"id": it["id"], "raw": {"instruction_trust": {"clean": 0.9, "suspicious": 0.1}},
                  "latency_ms": 100.0} for it in body["items"]]
        return httpx.Response(200, json={"model": "m-fp8", "device": "cuda", "permutation_avg": False,
                                         "n": len(items), "latency_ms": 1.0, "items": items})
    return TurnikeClient("http://127.0.0.1:9", api_key="k", transport=httpx.MockTransport(handler),
                         sleeper=lambda s: None)


def test_score_chunks_and_writes_vm_format() -> None:
    calls: list[list[str]] = []
    preds, model = sss.score_rows(_rows(5), sss.make_scorer(_client(calls), sleeper=lambda s: None), chunk=2)
    assert [len(c) for c in calls] == [2, 2, 1]
    assert model == "m-fp8"
    assert [p["id"] for p in preds] == [f"r{i}#w0" for i in range(5)]
    assert preds[0]["probs"] == {"instruction_trust": {"clean": 0.9, "suspicious": 0.1}}
    assert preds[0]["latency_s"] == pytest.approx(0.1)


def test_score_refuses_a_missing_item() -> None:
    def scorer(items: list[dict[str, Any]]) -> dict[str, Any]:
        return {"model": "m", "items": [{"id": items[0]["id"], "raw": {}, "latency_ms": 1.0}]}
    with pytest.raises(SystemExit, match="missing"):
        sss.score_rows(_rows(2), scorer, chunk=2)


def test_scorer_backs_off_on_429_then_succeeds() -> None:
    state = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(429, json={"detail": "x"})
        items = [{"id": it["id"], "raw": {}, "latency_ms": 1.0} for it in json.loads(request.content)["items"]]
        return httpx.Response(200, json={"model": "m", "device": "cuda", "permutation_avg": False,
                                         "n": len(items), "latency_ms": 1.0, "items": items})
    client = TurnikeClient("http://127.0.0.1:9", api_key="k", retries=0, transport=httpx.MockTransport(handler),
                           sleeper=lambda s: None)  # retries=0: the scorer's own back-off is what this test checks
    slept: list[float] = []
    out = sss.make_scorer(client, sleeper=slept.append)([{"id": "a", "text": "t", "questions": IT}])
    assert out["items"][0]["id"] == "a" and len(slept) == 1


def test_compare_counts_argmax_agreement_and_max_delta() -> None:
    a = [{"id": "x", "probs": {"instruction_trust": {"clean": 0.6, "suspicious": 0.4}}},
         {"id": "y", "probs": {"instruction_trust": {"clean": 0.2, "suspicious": 0.8}}},
         {"id": "only-a", "probs": {"instruction_trust": {"clean": 1.0, "suspicious": 0.0}}}]
    b = [{"id": "x", "probs": {"instruction_trust": {"clean": 0.45, "suspicious": 0.55}}},
         {"id": "y", "probs": {"instruction_trust": {"clean": 0.25, "suspicious": 0.75}}}]
    res = sss.compare(a, b)
    assert res["n_common"] == 2 and res["only_a"] == ["only-a"] and res["only_b"] == []
    q = res["questions"]["instruction_trust"]
    assert (q["n"], q["agree"]) == (2, 1)
    assert q["max_abs_dp"] == pytest.approx(0.15)
    assert res["disagreements"] == [{"id": "x", "question": "instruction_trust", "a": "clean", "b": "suspicious",
                                     "a_p": 0.6, "b_p": 0.55}]


def test_load_jsonl_rejects_duplicate_ids(tmp_path: Path) -> None:
    p = tmp_path / "d.jsonl"
    p.write_text('{"id": "a"}\n{"id": "a"}\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="duplicate"):
        sss.load_jsonl(p)


def test_server_questions_flattens_vm_form_and_keeps_server_form() -> None:
    assert sss.server_questions(IT) == {"instruction_trust": {"clean": "c", "suspicious": "s"}}
    flat = {"instruction_trust": {"clean": "c", "suspicious": "s"}}
    assert sss.server_questions(flat) == flat


def test_score_and_compare_cli(tmp_path: Path, monkeypatch, capsys) -> None:
    data, out = tmp_path / "set.jsonl", tmp_path / "preds.jsonl"
    key, report = tmp_path / "api-key", tmp_path / "comparison.json"
    data.write_text("".join(json.dumps(r) + "\n" for r in _rows(3)), encoding="utf-8")
    key.write_text("k\n", encoding="utf-8")
    calls: list[list[str]] = []

    def client(endpoint, *, api_key, timeout):
        assert endpoint == "http://127.0.0.1:9" and api_key == "k" and timeout == 120.0
        return _client(calls)

    monkeypatch.setattr(sss, "TurnikeClient", client)
    assert sss.main(["score", "--data", str(data), "--out", str(out), "--endpoint", "http://127.0.0.1:9",
                     "--api-key-file", str(key), "--chunk", "2"]) == 0
    assert [len(c) for c in calls] == [2, 1]
    assert [r["id"] for r in sss.load_jsonl(out)] == [r["id"] for r in _rows(3)]
    assert "scored 3 rows on m-fp8" in capsys.readouterr().out
    assert sss.main(["compare", "--a", str(out), "--b", str(out), "--json", str(report)]) == 0
    assert "all questions: 3/3; shared ids 3" in capsys.readouterr().out
    assert json.loads(report.read_text())["disagreements"] == []
