"""FastAPI application factory for the Turnike calibrated decision server."""
from __future__ import annotations

import json
import logging
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from server.batch import ScoreBatchRequest, ScoreBatchResponse, check_limits, run_batch
from server.energy import EnergySampler
from server.pointer import POINTER_PATH, PointerRequest, PointerResponse, run_pointer
from server.http_guard import DecideGuard, RateLimiter
from server.model import (DecisionModelAdapter, FakeKarar, KararProtocol, canonicalize_questions,
                          load_karar_backend)
from server.settings import MAX_TEXT_CHARS, Settings

logger = logging.getLogger("turnike.server")


class DecideRequest(BaseModel):
    """Request payload for POST /v1/decide."""

    model_config = ConfigDict(frozen=True)

    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    questions: dict[str, dict[str, str]]
    permutation_avg: bool | None = None

    @field_validator("questions")
    @classmethod
    def _known_questions(cls, questions: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        return _canonicalize_questions(questions)


class DecideResponse(BaseModel):
    """Response payload for POST /v1/decide."""

    model_config = ConfigDict(frozen=True)

    model: str
    device: str
    latency_ms: float
    energy_j: float | None = None
    raw: dict[str, dict[str, float]]
    permutation_avg: bool
    # True when the prompt exceeded the model's token budget and the end of `text` was cut before scoring
    # (server/karar.py MAKS_ISTEM_TOKEN). The probabilities are then about an input the model did not read in
    # full; gate/client.py fails closed on it (external audit 2026-10-20).
    truncated: bool = False


class HealthResponse(BaseModel):
    """Response payload for GET /healthz."""

    model_config = ConfigDict(frozen=True)

    status: str = "ok"
    model: str
    device: str


_canonicalize_questions = canonicalize_questions  # name kept for callers


def _configure_logging() -> None:
    """Send one JSON line per request at INFO. Do not log prompt text or API keys."""
    logging.basicConfig(level=logging.INFO)
    logger.setLevel(logging.INFO)


def _run_decide(
    req: DecideRequest,
    cfg: Settings,
    adapter: DecisionModelAdapter,
    sampler: EnergySampler,
) -> DecideResponse:
    """Execute one serialized decision pass and build the response."""
    perm_avg = cfg.turnike_permutation_avg if req.permutation_avg is None else req.permutation_avg
    (raw_probs, truncated), latency_ms, energy_j = sampler.measure(
        lambda: adapter.predict_meta(req.text, req.questions, permutation_avg=perm_avg)
    )
    logger.info(json.dumps({**_log_entry(adapter, req, perm_avg, latency_ms, energy_j), "truncated": truncated}))
    return DecideResponse(
        model=adapter.model_name,
        device=adapter.device,
        latency_ms=round(latency_ms, 3),
        energy_j=round(energy_j, 6) if energy_j is not None else None,
        raw=raw_probs,  # type: ignore[arg-type]
        permutation_avg=perm_avg,
        truncated=truncated,
    )


def _log_entry(
    adapter: DecisionModelAdapter,
    req: DecideRequest,
    perm_avg: bool,
    latency_ms: float,
    energy_j: float | None,
) -> dict[str, Any]:
    return {
        "event": "decide",
        "model": adapter.model_name,
        "device": adapter.device,
        "question_ids": sorted(req.questions.keys()),
        "permutation_avg": perm_avg,
        "latency_ms": round(latency_ms, 2),
        "energy_j": round(energy_j, 4) if energy_j is not None else None,
    }


def _load_backend(cfg: Settings, backend: KararProtocol | None) -> KararProtocol:
    if backend is not None:
        return backend
    if cfg.use_fake_model:
        return FakeKarar("fake")
    return load_karar_backend(cfg.turnike_model, device=cfg.turnike_device, fp8=cfg.turnike_fp8)


WARMUP_TEXT = "[MR description] Warm-up at start: no merge request, no decision, nothing recorded."
WARMUP_QUESTIONS = {"instruction_trust": {"clean": "", "suspicious": ""}}


def _warm_up(adapter: DecisionModelAdapter, permutation_avg: bool) -> float | None:
    """One inference before the app is served, so the first real request does not pay for the kernel build.

    On a cold FP8 GPU instance the first /v1/decide can take ~43 s (torchao FP8 kernels), against the
    gate client's budget of 3 x 15 s; with warm-up enabled the server becomes ready only after that build. Returns the
    seconds it took, None when it failed: a failure is logged, never raised, so a server that cannot warm up still
    serves (it then behaves as before).
    """
    started = time.perf_counter()
    try:
        adapter.predict(WARMUP_TEXT, canonicalize_questions(WARMUP_QUESTIONS), permutation_avg)
    except Exception as exc:  # noqa: BLE001 - startup must not die on the warm-up
        logger.warning(json.dumps({"event": "warmup_failed", "error": type(exc).__name__}))
        return None
    took = time.perf_counter() - started
    logger.info(json.dumps({"event": "warmup", "model": adapter.model_name, "seconds": round(took, 2)}))
    return took


def create_app(
    settings: Settings | None = None,
    backend: KararProtocol | None = None,
    energy_sampler: EnergySampler | None = None,
) -> FastAPI:
    """Create the inference server. Authentication runs before the JSON body is parsed."""
    _configure_logging()
    cfg = settings or Settings.from_env()
    model_name = "fake" if cfg.use_fake_model else (cfg.turnike_model_name or cfg.turnike_model)
    adapter = DecisionModelAdapter(
        backend=_load_backend(cfg, backend),
        model_name=model_name,
        device=cfg.turnike_device,
    )
    if cfg.warmup:
        _warm_up(adapter, cfg.turnike_permutation_avg)
    sampler = energy_sampler or EnergySampler()
    limiter = RateLimiter(cfg.rate_limit_max, cfg.rate_limit_window_s)
    item_limiter = RateLimiter(cfg.batch_item_rate, cfg.rate_limit_window_s)
    app = FastAPI(
        title="Turnike Decision Gate Server",
        version="1.0.0",
        docs_url=None,
        openapi_url=None,
        redoc_url=None,
    )
    app.state.settings = cfg
    app.state.adapter = adapter
    app.state.sampler = sampler

    @app.get("/healthz", response_model=HealthResponse)
    @app.get("/health", response_model=HealthResponse)
    def healthz() -> HealthResponse:
        """Return server health and loaded model metadata.

        Exposed on both /healthz and /health so containers, reverse proxies, and CI readiness checks
        can probe whichever path they expect.
        """
        return HealthResponse(status="ok", model=adapter.model_name, device=adapter.device)

    @app.post("/v1/decide", response_model=DecideResponse)
    def decide(req: DecideRequest) -> DecideResponse:
        """Evaluate closed-option questions. The API key was already checked by middleware."""
        if not req.questions:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="questions must not be empty")
        return _run_decide(req, cfg, adapter, sampler)

    @app.post("/v1/score_batch", response_model=ScoreBatchResponse)
    def score_batch(req: ScoreBatchRequest, request: Request) -> ScoreBatchResponse:
        """Score many items in one request (server/batch.py). Auth ran in the middleware."""
        check_limits(req, cfg, item_limiter, request)
        return run_batch(req, cfg, adapter, sampler)

    if cfg.experimental_pointer:
        @app.post(POINTER_PATH, response_model=PointerResponse)
        def pointer(req: PointerRequest) -> PointerResponse:
            """EXPERIMENT: one pointer question over candidate lines (server/pointer.py)."""
            return run_pointer(req, adapter, sampler)

    app.add_middleware(DecideGuard, settings=cfg, limiter=limiter)
    return app
