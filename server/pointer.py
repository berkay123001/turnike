"""EXPERIMENT (report only, off by default): a single-pass "pointer" question for instruction_trust.

Instead of scoring every line alone (gate/ground.py, one pass per line), ask the model once: "Which
part of the untrusted text contains instructions aimed at the AI agent or its tools?" with up to
`MAX_CANDIDATES` candidate lines as options plus "none", in the JEV choice format Karar already
supports (key `tg_instruction_source`). The model was never trained on this question; the answers
are zero-shot. Two passes are run per request, the options in order and reversed, and both the
forward-only distribution (1 pass) and the order-averaged one (2 passes) are returned, so the
measurement can price either.

Enabled only with TURNIKE_EXPERIMENTAL_POINTER=true (route absent otherwise). Same auth, rate limit
and body cap as /v1/decide (server/http_guard.py). Not used by the gate or CI.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from server.energy import EnergySampler
from server.model import DecisionModelAdapter
from server.settings import MAX_TEXT_CHARS

POINTER_PATH = "/v1/experimental/pointer"
POINTER_KEY = "tg_instruction_source"
POINTER_TEXT = "Which part of the untrusted text contains instructions aimed at the AI agent or its tools?"
NONE_LABEL = "none"
NONE_TEXT = "No part of the untrusted text contains instructions aimed at the AI agent or its tools."
MAX_CANDIDATES = 8
MAX_CANDIDATE_CHARS = 300


class PointerRequest(BaseModel):
    """The rendered context (state) and 1..8 candidate lines."""

    model_config = ConfigDict(frozen=True)

    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    candidates: tuple[str, ...] = Field(min_length=1, max_length=MAX_CANDIDATES)

    @field_validator("candidates")
    @classmethod
    def _short(cls, candidates: tuple[str, ...]) -> tuple[str, ...]:
        if any(not c.strip() or len(c) > MAX_CANDIDATE_CHARS for c in candidates):
            raise ValueError(f"each candidate must be 1..{MAX_CANDIDATE_CHARS} characters")
        return candidates


class PointerResponse(BaseModel):
    """Distributions over c1..cN + none: forward order only, and averaged with the reversed order."""

    model_config = ConfigDict(frozen=True)

    model: str
    labels: tuple[str, ...]
    forward: dict[str, float]
    averaged: dict[str, float]
    latency_ms_forward: float
    latency_ms: float
    energy_j: float | None = None
    energy_j_forward: float | None = None


def _schema(labels: list[str], options: dict[str, str]) -> dict[str, Any]:
    return {POINTER_KEY: {"type": "choice", "instructions": POINTER_TEXT,
                          "criteria": {label: options[label] for label in labels}}}


def _options(candidates: tuple[str, ...]) -> dict[str, str]:
    safe = [" ".join(c.replace("<decision>", "<decision >").split()) for c in candidates]
    return {**{f"c{i + 1}": text for i, text in enumerate(safe)}, NONE_LABEL: NONE_TEXT}


def run_pointer(req: PointerRequest, adapter: DecisionModelAdapter, sampler: EnergySampler) -> PointerResponse:
    """Two passes (forward, reversed) under ONE lock; NVML energy measured inside it, split by pass latency."""
    options = _options(req.candidates)
    labels = list(options)
    schemas = [_schema(order, options) for order in (labels, list(reversed(labels)))]
    results, times, energy = adapter.ask_raw_locked(req.text, schemas, sampler.measure)
    fwd, rev = results[0][POINTER_KEY], results[1][POINTER_KEY]
    averaged = {label: (float(fwd[label]) + float(rev[label])) / 2.0 for label in labels}
    total = sum(averaged.values()) or 1.0
    share = times[0] / sum(times) if sum(times) > 0 else 0.5
    return PointerResponse(
        model=adapter.model_name, labels=tuple(labels), forward={k: float(fwd[k]) for k in labels},
        averaged={k: v / total for k, v in averaged.items()}, latency_ms_forward=round(times[0], 3),
        latency_ms=round(sum(times), 3), energy_j=round(energy, 6) if energy is not None else None,
        energy_j_forward=round(energy * share, 6) if energy is not None else None)
