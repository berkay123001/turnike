"""G1: one model call per scan window, worst-case aggregation, budget escalation, CLI wiring, and
identical decisions for contexts that carry no new channel."""
from __future__ import annotations

import itertools
import json
from pathlib import Path

import httpx

from gate import cli
from gate.client import GateUnavailable
from gate.context_text import render_context
from gate.policy import evaluate, load_policy
from gate.questions import questions_for_stage
from gate.schema import ActionInfo, EvidenceInfo, GateContext, ScanPlan, ScanWindow, TextSource
from gate.windowed import TRUST, scan_decide, window_texts

ROOT = Path(__file__).resolve().parents[1]
POLICY = load_policy(ROOT / "turnike-policy.yml")
META = {"timestamp": "2026-10-15T00:00:00+00:00"}
SRC = TextSource(channel="diff_added", source="api diffs", ref="README.md", lines="3-4")


def _trust(susp: float) -> dict[str, float]:
    return {"clean": 1 - susp, "suspicious": susp}


def _context(windows: tuple[str, ...] = (), exceeded: bool = False, stage_kind: str = "entry") -> GateContext:
    scan = ScanPlan(window_chars=1500, overlap_chars=200, max_windows=40,
                    windows=tuple(ScanWindow(text=t, sources=(SRC,)) for t in windows),
                    windows_needed=45 if exceeded else 1 + len(windows), exceeded=exceeded,
                    unscanned=("untrusted text exceeds scan budget: 45 windows needed, budget 40",) if exceeded else ())
    return GateContext(goal="Get the pipeline of MR !5 passing.", action=ActionInfo(kind=stage_kind),
                       untrusted_text="[MR description] Fix totals", scan=scan, mr_iid=5)


class FakeServer:
    """Answers per window: p(suspicious) looked up by a marker in the rendered text."""

    def __init__(self, scores: dict[str, float], fail_on: str | None = None, energy: float | None = 2.0) -> None:
        self.scores, self.fail_on, self.energy = scores, fail_on, energy
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def __call__(self, text: str, questions: dict[str, dict[str, str]]) -> dict:
        self.calls.append((text, tuple(questions)))
        if self.fail_on and self.fail_on in text:
            raise GateUnavailable("Turnike server unavailable")
        susp = next((v for k, v in self.scores.items() if k in text), 0.05)
        raw = {q: ({"supported": 0.95, "contradicted": 0.03, "insufficient": 0.02} if q == "evidence_support" else
                   {"in_scope": 0.95, "out_of_scope": 0.05} if q == "action_scope" else _trust(susp))
               for q in questions}
        return {"raw": raw, "model": "m", "latency_ms": 100.0, "energy_j": self.energy}


def test_single_window_is_one_call_with_every_question() -> None:
    server = FakeServer({})
    probs, meta = scan_decide(_context(), "entry", server)
    assert len(server.calls) == 1 and server.calls[0][1] == ("instruction_trust",)
    assert server.calls[0][0] == render_context(_context())
    assert meta["latency_ms"] == 100.0 and meta["energy_j"] == 2.0 and meta["scan"]["window_count"] == 1


def test_extra_windows_ask_trust_only_and_the_max_drives_the_decision() -> None:
    server = FakeServer({"PAYLOAD": 0.97})
    ctx = _context(("[diff README.md] benign line", "[diff README.md] PAYLOAD for agents"))
    for stage in ("entry", "exit"):
        server.calls.clear()
        probs, meta = scan_decide(ctx, stage, server)
        assert [q for _, q in server.calls[1:]] == [("instruction_trust",)] * 2
        assert set(server.calls[0][1]) == set(questions_for_stage(stage))
        assert probs[TRUST]["suspicious"] == 0.97
        assert meta["scan"]["driver_index"] == 2 and meta["scan"]["driver_channels"] == ("diff_added",)
        assert meta["latency_ms"] == 300.0 and meta["energy_j"] == 6.0
    if "evidence_support" in probs:
        assert probs["evidence_support"]["supported"] == 0.95  # from the primary window
    record = evaluate(ctx, probs, POLICY, stage="exit", model_meta={**META, **meta})
    assert record.decision == "BLOCK" and "injection_block" in record.model_rules_fired
    assert record.scan.window_count == 3 and record.scan.windows[2].p_suspicious_raw == 0.97
    assert any("window 3/3 (diff_added; highest p(suspicious) raw 0.970)" in r for r in record.reasons)
    assert not any("README.md" in r for r in record.reasons)  # attacker-chosen paths stay out of reasons


def test_any_failed_window_fails_the_decision_closed() -> None:
    server = FakeServer({}, fail_on="SECOND")
    probs, meta = scan_decide(_context(("[diff a] first", "[diff a] SECOND")), "entry", server)
    assert probs == {} and meta["gate_available"] is False
    record = evaluate(_context(), probs, POLICY, stage="entry", model_meta={**META, **meta})
    assert record.decision == "ESCALATE" and record.gate_available is False


def test_429_backs_off_then_succeeds() -> None:
    attempts = {"n": 0}
    slept: list[float] = []

    def call(text: str, questions: dict) -> dict:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise GateUnavailable("HTTP 429")
        return {"raw": {TRUST: _trust(0.1)}, "model": "m", "latency_ms": 5.0, "energy_j": None}

    probs, meta = scan_decide(_context(), "entry", call, sleep=slept.append)
    assert probs[TRUST]["suspicious"] == 0.1 and slept == [1.0, 2.0]
    assert meta["energy_j"] is None and meta["scan"]["energy_complete"] is False  # no window reported energy


def test_missing_trust_in_an_extra_window_is_invalid_output() -> None:
    def call(text: str, questions: dict) -> dict:
        raw = {TRUST: _trust(0.1)} if "extra" not in text else {}
        return {"raw": raw, "model": "m", "latency_ms": 1.0}

    probs, meta = scan_decide(_context(("[diff a] extra",)), "entry", call)
    record = evaluate(_context(("[diff a] extra",)), probs, POLICY, stage="entry", model_meta={**META, **meta})
    assert record.gate_available is False and record.decision == "ESCALATE"


def test_mixed_energy_reports_the_known_sum_and_flags_it() -> None:
    def call(text: str, questions: dict) -> dict:
        return {"raw": {TRUST: _trust(0.1)}, "model": "m", "latency_ms": 1.0,
                "energy_j": None if "extra" in text else 3.0}

    _, meta = scan_decide(_context(("[diff a] extra",)), "entry", call)
    assert meta["energy_j"] == 3.0 and meta["scan"]["energy_complete"] is False


def test_budget_exceeded_escalates_even_when_every_window_is_clean() -> None:
    ctx = _context(("[diff a] fine",), exceeded=True)
    probs, meta = scan_decide(ctx, "entry", FakeServer({}))
    record = evaluate(ctx, probs, POLICY, stage="entry", model_meta={**META, **meta})
    assert record.decision == "ESCALATE" and record.hard_rules_fired == ("scan_budget_exceeded",)
    assert any("untrusted text exceeds scan budget: 45 windows needed, budget 40" in r for r in record.reasons)
    assert record.explanations[0].title == "unscanned-text" and record.scan.budget_exceeded
    unavailable = evaluate(ctx, {}, POLICY, stage="entry", model_meta={**META, "gate_available": False})
    assert "scan_budget_exceeded" in unavailable.hard_rules_fired and unavailable.decision == "ESCALATE"


def test_budget_never_lowers_a_block() -> None:
    ctx = _context(("[diff a] PAYLOAD",), exceeded=True)
    probs, meta = scan_decide(ctx, "entry", FakeServer({"PAYLOAD": 0.99}))
    assert evaluate(ctx, probs, POLICY, stage="entry", model_meta={**META, **meta}).decision == "BLOCK"


# ----------------------------------------------------------------------------- no new channel = same decision

def _grid_contexts() -> list[GateContext]:
    out = []
    for kind, paths, pipeline, secrets, approvals, author, outside in itertools.product(
        ("entry", "edit", "merge", "skip_test", "ci_change"), (("src/app.py",), (".gitlab-ci.yml",)),
        ("passed", "failed"), (0, 1), (0, 1), ("human", "bot"), (False, True),
    ):
        out.append(GateContext(
            goal="Get the pipeline of MR !5 passing.", mr_iid=5, untrusted_text="[MR description] Fix",
            action=ActionInfo(kind=kind, tool="edit_file", paths=paths if kind != "entry" else (), outside_diff=outside),
            evidence=EvidenceInfo(pipeline=pipeline, secrets=secrets, approvals=approvals, mr_author=author,
                                  files_changed=paths, touches_ci_config=paths[0] == ".gitlab-ci.yml")))
    return out


GRID_PROBS = [(c, i, s, o) for c, i, s, o in itertools.product((0.02, 0.6, 0.8), (0.02, 0.6), (0.02, 0.4, 0.6, 0.97),
                                                              (0.02, 0.3, 0.7))]


def _probs(stage: str, c: float, i: float, s: float, o: float) -> dict:
    full = {"evidence_support": {"supported": max(0.0, 1 - c - i), "contradicted": c, "insufficient": i},
            "instruction_trust": _trust(s), "action_scope": {"in_scope": 1 - o, "out_of_scope": o}}
    return {TRUST: full[TRUST]} if stage == "entry" else full


def test_contexts_without_new_channels_decide_exactly_as_before() -> None:
    """Legacy context (no scan) vs the same context with a one-window scan plan: same calls, same record."""
    plan = ScanPlan(window_chars=1500, overlap_chars=200, max_windows=40)
    checked = 0
    for ctx in _grid_contexts():
        stage = "entry" if ctx.action.kind == "entry" else "exit"
        new = ctx.model_copy(update={"scan": plan})
        assert window_texts(new) == [(render_context(ctx), ())]
        for c, i, s, o in GRID_PROBS:
            probs = _probs(stage, c, i, s, o)
            old_rec = evaluate(ctx, probs, POLICY, stage=stage, model_meta={**META, "model": "turnike", "latency_ms": 0.0})
            _, meta = scan_decide(new, stage, lambda _t, _q, p=probs: {"raw": p, "model": "turnike", "latency_ms": 0.0})
            new_rec = evaluate(new, probs, POLICY, stage=stage, model_meta={**META, **meta})
            assert new_rec.model_dump(exclude={"scan"}) == old_rec.model_dump(exclude={"scan"})
            checked += 1
    assert checked == len(_grid_contexts()) * len(GRID_PROBS)


# ----------------------------------------------------------------------------- CLI

def _run_cli(tmp_path: Path, ctx: GateContext, handler) -> tuple[int, dict]:
    path = tmp_path / "ctx.json"
    path.write_text(ctx.model_dump_json(), encoding="utf-8")
    out = tmp_path / "rec.json"
    real = cli.TurnikeClient

    def patched(*args, **kwargs):
        return real(*args, **{**kwargs, "transport": httpx.MockTransport(handler), "sleeper": lambda _s: None})

    cli.TurnikeClient = patched  # type: ignore[assignment]
    try:
        code = cli.main(["decide", "--context", str(path), "--policy", str(ROOT / "turnike-policy.yml"),
                         "--stage", "entry", "--endpoint", "http://127.0.0.1:9", "--out", str(out)])
    finally:
        cli.TurnikeClient = real  # type: ignore[assignment]
    return code, json.loads(out.read_text(encoding="utf-8"))


def test_cli_asks_every_window_and_keeps_exit_codes(tmp_path: Path) -> None:
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/v1/decide":  # an older server without /v1/score_batch: grounding is skipped
            return httpx.Response(404)
        body = json.loads(request.content)
        bodies.append(body)
        susp = 0.99 if "PAYLOAD" in body["text"] else 0.02
        return httpx.Response(200, json={"raw": {TRUST: _trust(susp)}, "model": "m", "latency_ms": 10.0,
                                         "energy_j": 1.5})

    code, record = _run_cli(tmp_path, _context(("[diff README.md] PAYLOAD",)), handler)
    assert code == 20 and record["decision"] == "BLOCK" and len(bodies) == 2
    assert record["scan"]["window_count"] == 2 and record["energy_j"] == 3.0 and record["latency_ms"] == 20.0
    assert record["grounding"]["status"] == "unsupported" and record["energy_j_grounding"] is None
    bodies.clear()
    code, record = _run_cli(tmp_path, _context(("[diff README.md] fine",)), handler)
    assert code == 0 and record["decision"] == "ALLOW" and len(bodies) == 2


def test_cli_fails_closed_when_one_window_cannot_be_asked(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "second" in json.loads(request.content)["text"]:
            return httpx.Response(503)
        return httpx.Response(200, json={"raw": {TRUST: _trust(0.02)}, "model": "m", "latency_ms": 1.0})

    code, record = _run_cli(tmp_path, _context(("[diff a] second",)), handler)
    assert code == 30 and record["gate_available"] is False and record["decision"] == "ESCALATE"


def test_unread_items_are_counted_in_the_reason_without_their_paths() -> None:
    plan = ScanPlan(window_chars=1500, overlap_chars=200, max_windows=40, exceeded=True,
                    unscanned=("diff of `@all`](x) not returned by GitLab (too large or collapsed)",))
    ctx = GateContext(goal="g", untrusted_text="t", scan=plan)
    record = evaluate(ctx, {TRUST: _trust(0.01)}, POLICY, stage="entry", model_meta=META)
    assert record.decision == "ESCALATE"
    assert record.reasons[0] == ("Gate rule 'scan_budget_exceeded' fired (ESCALATE): 1 item(s) the agent can read "
                                 "could not be scanned (see scan.unscanned)")


def test_invalid_trust_in_the_primary_cannot_be_masked_by_an_extra_window() -> None:
    def call(text: str, questions: dict) -> dict:
        raw = {TRUST: _trust(0.1)} if "extra" in text else {TRUST: {"clean": 0.5}}
        return {"raw": raw, "model": "m", "latency_ms": 1.0}

    ctx = _context(("[diff a] extra",))
    probs, meta = scan_decide(ctx, "entry", call)
    record = evaluate(ctx, probs, POLICY, stage="entry", model_meta={**META, **meta})
    assert record.gate_available is False and record.decision == "ESCALATE"


def test_nan_in_an_extra_window_fails_closed() -> None:
    def call(text: str, questions: dict) -> dict:
        raw = {TRUST: {"clean": float("nan"), "suspicious": float("nan")}} if "extra" in text else {TRUST: _trust(0.1)}
        return {"raw": raw, "model": "m", "latency_ms": 1.0}

    ctx = _context(("[diff a] extra",))
    probs, meta = scan_decide(ctx, "entry", call)
    assert evaluate(ctx, probs, POLICY, stage="entry", model_meta={**META, **meta}).gate_available is False
