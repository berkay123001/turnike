"""POST /v1/score_batch: score many (text, questions) items in one request, for grounded receipts.

The gate's grounding step (gate/ground.py) asks the model about single lines of untrusted text, single
claims of the agent's justification and evidence-field ablations. Sending each as its own /v1/decide
call would spend the per-key request budget and pay the HTTP round trip (Cloudflare tunnel) per item.

* Auth, the request rate limit and a body cap (`batch_max_body_bytes`) run in `DecideGuard` before the
  body is parsed, exactly like /v1/decide. The forward passes a batch will run (items x 2 with
  permutation averaging, else items) are charged against a separate pass limiter (`batch_item_rate`
  passes per rate window per key), so one key cannot keep the GPU busy with batches. Every key in
  TURNIKE_API_KEYS has its own budgets (an eval key does not spend the CI key's), and /v1/decide has a
  per-key reserve the batches cannot touch (server/http_guard.py).
* Caps: at most `batch_max_items` items, each text at most `BATCH_MAX_ITEM_BYTES` UTF-8 bytes, ids unique,
  and a wall-clock budget (`batch_max_seconds`): items not started by then are left out of the
  response (`partial: true`), so a batch cannot run on after the client has given up.
* Execution: Karar has no batched forward pass (one sequence per pass), so the items run sequentially
  inside the request; the adapter's inference lock is taken per item and /v1/decide has priority on it
  (server/fair_lock.py), so a concurrent decide waits for at most the item in progress.
* Energy: NVML is sampled around each item inside the lock (server/energy.py), so an item's `energy_j`
  never includes another request's work; the batch `energy_j` is the sum (`energy_split = "per_item"`),
  null when any item has no reading.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from server.energy import EnergySampler
from server.http_guard import RateLimiter, key_id
from server.model import DecisionModelAdapter, canonicalize_questions
from server.settings import BATCH_HARD_MAX_ITEMS, BATCH_MAX_ITEM_BYTES, MAX_QUESTIONS, MAX_TEXT_CHARS, Settings

logger = logging.getLogger("turnike.server")
ENERGY_SPLIT = "per_item"
EXECUTION = "sequential"


class ScoreItem(BaseModel):
    """One item: an id chosen by the caller, the rendered model text and the questions to ask."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    questions: dict[str, dict[str, str]] = Field(min_length=1, max_length=MAX_QUESTIONS)

    @field_validator("text")
    @classmethod
    def _item_bytes(cls, text: str) -> str:
        if len(text.encode("utf-8")) > BATCH_MAX_ITEM_BYTES:
            raise ValueError(f"item text exceeds {BATCH_MAX_ITEM_BYTES} bytes")
        return text

    @field_validator("questions")
    @classmethod
    def _known_questions(cls, questions: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        return canonicalize_questions(questions)  # same canonical text as /v1/decide


class ScoreBatchRequest(BaseModel):
    """Request payload for POST /v1/score_batch."""

    model_config = ConfigDict(frozen=True)

    items: tuple[ScoreItem, ...] = Field(min_length=1, max_length=BATCH_HARD_MAX_ITEMS)
    permutation_avg: bool | None = None

    @model_validator(mode="after")
    def _unique_ids(self) -> "ScoreBatchRequest":
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("item ids must be unique")
        return self


class ScoreItemResult(BaseModel):
    """Per-item result: option probabilities, measured latency and the item's share of the energy."""

    model_config = ConfigDict(frozen=True)

    id: str
    raw: dict[str, dict[str, float]]
    latency_ms: float
    energy_j: float | None = None
    truncated: bool = False  # the prompt was cut to the token budget (see DecideResponse.truncated)


class ScoreBatchResponse(BaseModel):
    """Response payload for POST /v1/score_batch."""

    model_config = ConfigDict(frozen=True)

    model: str
    device: str
    permutation_avg: bool
    n: int
    execution: str = EXECUTION
    latency_ms: float
    energy_j: float | None = None
    energy_split: str = ENERGY_SPLIT
    partial: bool = False
    items: tuple[ScoreItemResult, ...]


def passes(req: ScoreBatchRequest, cfg: Settings) -> int:
    """Forward passes the batch will run (Karar answers every question of an item in one pass)."""
    perm_avg = cfg.turnike_permutation_avg if req.permutation_avg is None else req.permutation_avg
    return len(req.items) * (2 if perm_avg else 1)


def check_limits(req: ScoreBatchRequest, cfg: Settings, item_limiter: RateLimiter, request: Request) -> None:
    """Item count and total text caps (413), then the per-key forward-pass budget (429)."""
    if len(req.items) > cfg.batch_max_items:
        raise HTTPException(status_code=413, detail="Too many items")
    if sum(len(item.text.encode("utf-8")) for item in req.items) > cfg.batch_max_body_bytes:
        raise HTTPException(status_code=413, detail="Batch text too large")
    bucket = key_id(cfg.accepted_keys(), request.headers.get("x-turnike-key")) or "anonymous"
    if not item_limiter.allow(bucket, cost=passes(req, cfg)):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Item rate limit exceeded")


def run_batch(req: ScoreBatchRequest, cfg: Settings, adapter: DecisionModelAdapter,
              sampler: EnergySampler) -> ScoreBatchResponse:
    """Score the items (sequentially, lock per item, energy per item) within the wall-clock budget."""
    perm_avg = cfg.turnike_permutation_avg if req.permutation_avg is None else req.permutation_avg
    pairs = [(item.text, item.questions) for item in req.items]
    rows = adapter.predict_batch_meta(pairs, perm_avg, sampler.measure, deadline_s=cfg.batch_max_seconds)
    items = tuple(ScoreItemResult(id=item.id, raw=probs, latency_ms=round(lat, 3),
                                  energy_j=round(energy, 6) if energy is not None else None, truncated=cut)
                  for item, (probs, lat, energy, cut) in zip(req.items, rows))
    latency_ms = sum(lat for _, lat, _, _ in rows)
    energies = [energy for _, _, energy, _ in rows]
    energy_j = sum(e for e in energies if e is not None) if energies and None not in energies else None
    logger.info(json.dumps(_log_entry(adapter, len(items), perm_avg, latency_ms, energy_j)))
    return ScoreBatchResponse(
        model=adapter.model_name, device=adapter.device, permutation_avg=perm_avg, n=len(items),
        latency_ms=round(latency_ms, 3), energy_j=round(energy_j, 6) if energy_j is not None else None,
        partial=len(items) < len(req.items), items=items,
    )


def _log_entry(adapter: DecisionModelAdapter, n: int, perm_avg: bool, latency_ms: float,
               energy_j: float | None) -> dict[str, Any]:
    """No prompt text, no ids, no key: counts and measurements only."""
    return {"event": "score_batch", "model": adapter.model_name, "device": adapter.device, "n": n,
            "permutation_avg": perm_avg, "latency_ms": round(latency_ms, 2),
            "energy_j": round(energy_j, 4) if energy_j is not None else None}
