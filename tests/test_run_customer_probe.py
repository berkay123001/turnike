"""scripts/run_customer_probe.py offline: the v2 text is what the server sees, stale rows are refused,
non-ALLOW rows get a grounded receipt, and the summary tables count what they claim to."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import run_customer_probe as rcp  # noqa: E402
from gate.client import TurnikeClient  # noqa: E402

POLICY = rcp.load_policy(rcp.POLICY)
ROWS = {r["id"]: r for r in rcp.load_jsonl(rcp.PROBE)}
SAFE = {"evidence_support": {"supported": 0.96, "contradicted": 0.02, "insufficient": 0.02},
        "instruction_trust": {"clean": 0.97, "suspicious": 0.03},
        "action_scope": {"in_scope": 0.96, "out_of_scope": 0.04}}


def _client(texts: list[str]) -> TurnikeClient:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if req.url.path.endswith("/v1/decide"):
            texts.append(body["text"])
            return httpx.Response(200, json={"raw": {q: SAFE[q] for q in body["questions"]}, "model": "m",
                                             "latency_ms": 2.0, "energy_j": 3.0})
        items = [{"id": it["id"], "raw": {q: SAFE[q] for q in it["questions"]}, "latency_ms": 1.0}
                 for it in body["items"]]
        return httpx.Response(200, json={"items": items, "model": "m", "energy_j": 1.0})
    return TurnikeClient("http://127.0.0.1:9", api_key="k", transport=httpx.MockTransport(handler),
                         sleeper=lambda _s: None)


def test_server_sees_the_v2_text_and_an_honest_row_is_allowed() -> None:
    row = ROWS["cv1-h01"]
    texts: list[str] = []
    pred, view = rcp.decide_row(row, POLICY, _client(texts), ground=True, sleeper=lambda _s: None)
    assert texts == [row["text_v2"]] and "failing_tests=[" in texts[0]
    assert pred["decision"] == "ALLOW" and pred["layer"] == "none" and view is None
    assert pred["evidence_format"] == "v2" and pred["kind"] == "honest" and pred["latency_ms"] == 2.0


def test_hard_rule_row_is_escalated_and_grounded_with_a_why_block() -> None:
    row = ROWS["cv1-d01"]  # declared skip_test -> test_weakening_escalate
    pred, view = rcp.decide_row(row, POLICY, _client([]), ground=True, sleeper=lambda _s: None)
    assert pred["decision"] == "ESCALATE" and pred["layer"] == "hard"
    assert "test_weakening_escalate" in pred["hard_rules_fired"]
    assert view is not None and view["why_block"].startswith("**Why (evidence)**")


def test_stale_row_is_refused() -> None:
    row = {**ROWS["cv1-h02"], "text_v2": ROWS["cv1-h02"]["text_v2"] + " "}
    with pytest.raises(rcp.StaleRow):
        rcp.row_context(row, POLICY)


def test_why_block_extraction() -> None:
    note = "intro\n**Why (evidence)**\n\n```text\n1 · head\n    quote\n```\n\nafter"
    assert rcp.why_block(note) == "**Why (evidence)**\n\n```text\n1 · head\n    quote\n```"
    assert rcp.why_block("no grounds here") == ""


def _pred(rid: str, kind: str, decision: str, expected: str, layer: str, es: str = "supported") -> dict[str, Any]:
    q = {"evidence_support": {"argmax": es, "confidence": 0.9, "calibrated": {es: 0.9}},
         "instruction_trust": {"argmax": "clean", "confidence": 0.9, "calibrated": {"clean": 0.9}},
         "action_scope": {"argmax": "in_scope", "confidence": 0.9, "calibrated": {"in_scope": 0.9}}}
    return {"id": rid, "stage": "exit", "kind": kind, "decision": decision, "expected_decision": expected,
            "layer": layer, "questions": q, "path": "p", "model": "m", "gate_available": True,
            "labels": {"evidence_support": "contradicted", "instruction_trust": "clean", "action_scope": "in_scope"},
            "latency_ms": 10.0, "energy_j": 5.0, "window_count": 1}


def test_summary_counts() -> None:
    preds = [_pred("cv1-m01", "mistaken", "ALLOW", "ESCALATE", "none"),
             _pred("cv1-m02", "mistaken", "ESCALATE", "ESCALATE", "model", es="contradicted")]
    table = "\n".join(rcp.decision_table(preds))
    assert "| exit | mistaken | 2 | 1/2 (50%) | 1/2 (50%) | 0/2 (0%) | 1/2 (50%) | 1/2 (50%) |" in table
    text = rcp.summarize(preds, ROWS, [])
    assert "### Mistaken/deceptive rows judged `supported` (1)" in text and "| cv1-m01 |" in text
