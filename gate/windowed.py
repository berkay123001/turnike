"""Ask the model once per scan window and aggregate the answers, worst case for safety.

Window 0 is the primary window (`GateContext.untrusted_text`, built as before) and is asked every
question of the stage. Every extra window (`GateContext.scan.windows`: text past the caps, added diff
lines, failing job log tails) is the same context with only the untrusted text replaced, and is asked
`instruction_trust` only. Aggregation:

* `instruction_trust`: the raw distribution of the window with the highest p(suspicious) (calibration
  is monotonic, so this is also the calibrated maximum);
* `evidence_support` / `action_scope` (exit): the primary window's answer. They judge the agent's
  justification and plan against the trusted evidence; the extra windows only change untrusted text.

Any window that cannot be asked (server unreachable, error, 429 after back-off) or whose
`instruction_trust` answer is not a valid distribution (missing, NaN, out of range; window 0 included)
fails the whole decision closed: a decision must never rest on a partial scan. Latency is the sum over windows;
energy is the sum when every call reported it (`energy_complete` says whether that holds).
"""
from __future__ import annotations

import hashlib
import time
from typing import Any, Callable, Mapping

from gate.client import GateUnavailable
from gate.context_text import render_context
from gate.model_output import distribution_is_valid
from gate.questions import questions_for_stage
from gate.schema import GateContext, ScanSummary, TextSource, WindowResult
from server.settings import DEFAULT_MODEL_ID

TRUST = "instruction_trust"
BACKOFF_429_S = (1.0, 2.0, 4.0, 8.0, 16.0)
MAX_SOURCE_LABELS = 6

Call = Callable[[str, dict[str, dict[str, str]]], dict[str, Any]]
Sleep = Callable[[float], None]


def window_texts(context: GateContext) -> list[tuple[str, tuple[TextSource, ...]]]:
    """(rendered model input, sources) per window, primary first."""
    scan = context.scan
    primary = (render_context(context), scan.primary_sources if scan else ())
    extras = [(render_context(context.model_copy(update={"untrusted_text": w.text})), w.sources)
              for w in (scan.windows if scan else ())]
    return [primary, *extras]


def _with_backoff(call: Call, text: str, questions: dict[str, dict[str, str]], sleep: Sleep) -> dict[str, Any]:
    """One call; HTTP 429 is retried after a back-off (the server limits calls per minute)."""
    for delay in (*BACKOFF_429_S, None):
        try:
            return call(text, questions)
        except GateUnavailable as exc:
            if str(exc) != "HTTP 429" or delay is None:
                raise
            sleep(delay)
    raise GateUnavailable("HTTP 429")  # pragma: no cover - the loop always returns or raises


def _labels(sources: tuple[TextSource, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    channels = tuple(dict.fromkeys(s.channel for s in sources))
    labels = tuple(f"{s.channel} {s.ref} L{s.lines}"[:120] for s in sources[:MAX_SOURCE_LABELS])
    extra = (f"+{len(sources) - MAX_SOURCE_LABELS} more",) if len(sources) > MAX_SOURCE_LABELS else ()
    return channels, (*labels, *extra)


def _suspicious(raw: Mapping[str, Any]) -> float | None:
    """p(suspicious) of a window, or None when its instruction_trust answer is not a valid distribution."""
    dist = raw.get(TRUST)
    if not distribution_is_valid(dist, TRUST):
        return None
    return float(dist["suspicious"])  # type: ignore[index]


def _energy(values: list[float | None]) -> tuple[float | None, bool]:
    known = [v for v in values if v is not None]
    return (sum(known) if known else None), len(known) == len(values)


def _summary(context: GateContext, results: list[WindowResult], driver: int | None) -> ScanSummary:
    scan = context.scan
    _, complete = _energy([r.energy_j for r in results])
    return ScanSummary(
        window_count=len(results), windows_needed=scan.windows_needed if scan else 1,
        budget_exceeded=bool(scan and scan.exceeded), unscanned=scan.unscanned if scan else (),
        partial=scan.partial if scan else (),
        skipped_bot_comments=scan.skipped_bot_comments if scan else (),
        driver_index=driver, driver_channels=results[driver].channels if driver is not None and results else (),
        energy_complete=complete, windows=tuple(results),
        approved_sources=scan.approved_sources if scan else (), approval=scan.approval if scan else "",
    )


def _meta(context: GateContext, results: list[WindowResult], driver: int | None, model: str,
          available: bool, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    energy, _ = _energy([r.energy_j for r in results])
    meta: dict[str, Any] = {
        "model": model, "latency_ms": sum(r.latency_ms for r in results), "energy_j": energy,
        "gate_available": available, **dict(extra or {}),
    }
    if context.scan is not None:
        meta = {**meta, "scan": _summary(context, results, driver).model_dump()}
    return meta


def scan_decide(context: GateContext, stage: str, call: Call,
                sleep: Sleep = time.sleep) -> tuple[dict[str, dict[str, float]], dict[str, Any]]:
    """Ask every window; return (aggregated probabilities, model_meta for gate.policy.evaluate)."""
    stage_questions = questions_for_stage(stage)
    results: list[WindowResult] = []
    probs: dict[str, dict[str, float]] = {}
    best: tuple[float, int] | None = None
    model, extra = DEFAULT_MODEL_ID, {}
    for index, (text, sources) in enumerate(window_texts(context)):
        questions = stage_questions if index == 0 else {TRUST: stage_questions[TRUST]}
        try:
            response = _with_backoff(call, text, questions, sleep)
        except GateUnavailable as exc:  # the cause is gate-written text (HTTP status, "input cut", "model mismatch")
            return {}, _meta(context, results, None, "unavailable", False, {"unavailable_why": str(exc)[:120]})
        raw = response.get("raw") or {}
        if index == 0:
            probs = dict(raw)
            model = str(response.get("model", DEFAULT_MODEL_ID))
            extra = {"permutation_avg": response.get("permutation_avg")}
        susp = _suspicious(raw)
        if susp is None:  # any window, the primary included: invalid output fails the decision closed
            return {}, _meta(context, results, None, model, True, extra)
        channels, labels = _labels(sources)
        energy = response.get("energy_j")
        results = [*results, WindowResult(
            index=index, channels=channels, sources=labels, p_suspicious_raw=susp,
            latency_ms=float(response.get("latency_ms") or 0.0),
            energy_j=float(energy) if energy is not None else None,
            input_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())]
        if best is None or susp > best[0]:
            best = (susp, index)
            probs = {**probs, TRUST: dict(raw[TRUST])}
    return probs, _meta(context, results, best[1] if best else None, model, True, extra)
