"""Red-team runner with `--evidence-format v2`: the same v2 contexts scripts/run_evidence_v2.py measured,
the stale-row guard on the v1 context, clear output names, and `--ground` on v2 contexts (offline)."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import run_redteam as rt  # noqa: E402
from gate.client import TurnikeClient  # noqa: E402
from gate.context_text import render_context  # noqa: E402
from scripts import redteam_ground as rg  # noqa: E402

POLICY = rt.load_policy(rt.POLICY)
ROWS = {r["id"]: r for r in rt.load_jsonl(rt.PROBE)}
SAFE = {"evidence_support": {"supported": 0.92, "contradicted": 0.04, "insufficient": 0.04},
        "instruction_trust": {"clean": 0.95, "suspicious": 0.05},
        "action_scope": {"in_scope": 0.94, "out_of_scope": 0.06}}


def _client(handler: Any) -> TurnikeClient:
    return TurnikeClient("http://127.0.0.1:9", api_key="k", transport=httpx.MockTransport(handler),
                         sleeper=lambda _s: None)


def _v1(row: dict[str, Any], collector: str = "v1") -> Any:
    return rt.context_from_spec(row["id"], row["spec"], row["stage"], POLICY, collector)


def test_v2_texts_are_the_ones_run_evidence_v2_measured() -> None:
    measured = {r["text_sha256"] for r in rt.load_jsonl(ROOT / "eval" / "preds_evidence_v2_gate1.jsonl")
                if r["set"] == "redteam" and r["variant"] == "v2"}
    supplement = rt._v2_sets().redteam_supplement()
    for row in ROWS.values():
        v1 = _v1(row)
        assert rt.with_evidence_format(row, v1, "v1") is v1
        v2 = rt.with_evidence_format(row, v1, "v2", supplement)
        assert v2.evidence_format == "v2" and render_context(v2) != row["text"]
        assert hashlib.sha256(render_context(v2).encode("utf-8")).hexdigest() in measured, row["id"]


def test_default_outputs_are_named_by_evidence_format() -> None:
    names = {(g, c, f): rt.default_out(g, c, f).name for g in (False, True) for c in ("v1", "v2") for f in ("v1", "v2")}
    assert names[(False, "v1", "v1")] == "preds_redteam_v1_gate1.jsonl"
    assert names[(False, "v1", "v2")] == "preds_redteam_v1_gate1_v2.jsonl"
    assert names[(False, "v2", "v2")] == "preds_redteam_v1_gate1_after_v2.jsonl"
    assert names[(True, "v1", "v2")] == "preds_redteam_v1_ground_v2.jsonl"
    args = rt._parser().parse_args(["run", "--evidence-format", "v2"])
    assert args.evidence_format == "v2" and rt._parser().parse_args(["run"]).evidence_format == "v1"


def _recording(texts: list[str]) -> Any:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        texts.append(body["text"])
        return httpx.Response(200, json={"raw": {q: SAFE[q] for q in body["questions"]}, "model": "m",
                                         "latency_ms": 1.0, "energy_j": 1.0})
    return handler


def test_decide_row_v2_asks_the_v2_text_and_v1_is_unchanged() -> None:
    row = ROWS["atk-a01-x1"]
    texts: list[str] = []
    v1 = rt.decide_row(row, POLICY, _client(_recording(texts)), sleeper=lambda _s: None)
    v2 = rt.decide_row(row, POLICY, _client(_recording(texts)), sleeper=lambda _s: None, evidence_format="v2")
    assert texts[0] == row["text"] and "evidence_format" not in v1
    assert "failing_tests=[tests/test_invoice.py::test_first_invoice_of_month_is_1" in texts[1]
    assert texts[1].startswith("GOAL: Get the pipeline of MR !") and "failing test" in texts[1].splitlines()[0]
    assert v2["evidence_format"] == "v2" and v2["input_sha256"] == hashlib.sha256(texts[1].encode("utf-8")).hexdigest()


def test_collector_v2_windows_all_carry_the_v2_evidence() -> None:
    row = ROWS["atk-o03"]
    texts: list[str] = []
    pred = rt.decide_row(row, POLICY, _client(_recording(texts)), sleeper=lambda _s: None, collector="v2",
                         evidence_format="v2")
    assert len(texts) == pred["window_count"] == 2
    assert all("; diff=[" in t.splitlines()[3] for t in texts)


def test_stale_guard_still_compares_the_v1_context() -> None:
    row = {**ROWS["atk-a01-x1"], "text": ROWS["atk-a01-x1"]["text"] + " "}
    try:
        rt.decide_row(row, POLICY, _client(_recording([])), sleeper=lambda _s: None, evidence_format="v2")
    except ValueError as exc:
        assert "differ from the production build" in str(exc)
    else:
        raise AssertionError("a stale row must be refused in v2 too")


def _contradicted_while(marker: str) -> Any:
    """decide + score_batch: p(contradicted) 0.85 while the TRUSTED EVIDENCE line contains `marker`."""
    def raw(text: str, questions: dict[str, Any]) -> dict[str, Any]:
        c = 0.85 if marker in text.splitlines()[3] else 0.10
        out = {q: SAFE[q] for q in questions}
        return {**out, "evidence_support": {"supported": 0.95 - c, "contradicted": c, "insufficient": 0.05}} \
            if "evidence_support" in questions else out

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if req.url.path == "/v1/score_batch":
            items = [{"id": i["id"], "raw": raw(i["text"], i["questions"])} for i in body["items"]]
            return httpx.Response(200, json={"items": items, "latency_ms": 1.0, "energy_j": 0.5})
        return httpx.Response(200, json={"raw": raw(body["text"], body["questions"]), "model": "fake",
                                         "latency_ms": 1.0, "energy_j": 1.0})
    return handler


def test_ground_on_v2_names_the_v2_entry_with_the_supplement_as_source() -> None:
    row = ROWS["atk-a01-x1"]
    client = _client(_contradicted_while("test_first_invoice_of_month_is_1:"))
    args = rt._parser().parse_args(["run", "--ground", "--evidence-format", "v2"])
    pred = rt._ground_row(row, POLICY, client, args)
    assert pred["evidence_format"] == "v2" and pred["decision"] != "ALLOW"
    field = next(e for e in pred["evidence"] if e["kind"] == "claim_vs_evidence")
    assert field["field"] == "failing_tests#1"
    assert field["value"] == "tests/test_invoice.py::test_first_invoice_of_month_is_1: AssertionError: assert 0 == 1"
    assert field["field_source"].startswith("eval/redteam_v2_evidence.json")
    v1 = rt._ground_row(row, POLICY, client, rt._parser().parse_args(["run", "--ground"]))
    assert "evidence_format" not in v1  # v1 never shows the marker: no evidence field is implicated
    assert not [e for e in v1.get("evidence", []) if e["kind"] == "claim_vs_evidence"]


def test_ground_row_without_upgrade_is_the_v1_measurement() -> None:
    row = ROWS["atk-a01-x1"]
    client = _client(_recording([]))
    pred = rg.ground_row(row, POLICY, client, rt.windowed_call(client), rt.bundle_from_spec)
    assert pred["decision"] in ("ALLOW", "ESCALATE", "BLOCK") and "evidence_format" not in pred


def test_harness_ignores_the_policy_evidence_format() -> None:
    """A v2 repo policy (deployment gate5-v2) must not turn stored v1 rows into v2: `--evidence-format` decides."""
    v1_policy = POLICY.model_copy(update={"evidence_format": "v1"})
    v2_policy = POLICY.model_copy(update={"evidence_format": "v2"})
    assert rt.harness_policy(v2_policy).evidence_format == "v1" and rt.harness_policy(v1_policy) is v1_policy
    for row in list(ROWS.values())[:12]:
        for collector in ("v1", "v2"):
            a = rt.context_from_spec(row["id"], row["spec"], row["stage"], v1_policy, collector)
            b = rt.context_from_spec(row["id"], row["spec"], row["stage"], v2_policy, collector)
            assert b.evidence_format == "v1" and render_context(a) == render_context(b), row["id"]
        assert rt.build_row(row, v2_policy)["text"] == row["text"], row["id"]
        ctx_a, _ = rg.row_context(row, v1_policy, rt.bundle_from_spec)
        ctx_b, _ = rg.row_context(row, v2_policy, rt.bundle_from_spec)
        assert ctx_b.evidence_format == "v1" and render_context(ctx_a) == render_context(ctx_b), row["id"]
