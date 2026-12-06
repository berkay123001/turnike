"""Server settings loaded from environment variables using Pydantic v2.

The Hugging Face model id and revision live only here.

Model resolution (Settings.from_env): TURNIKE_MODEL if set; else the local merged checkpoint
"turnike-9b-gate8-r2-fp8" from TURNIKE_MODEL_PATH when that directory exists (reported as
TURNIKE_MODEL_NAME, else DEFAULT_MODEL_NAME); else the pinned Hugging Face id below (fallback).
Rollback to gate5 (deployed 2026-10-16 to 2026-10-21): TURNIKE_MODEL_PATH=~/modeller/turnike-9b-gate5-fp8
TURNIKE_MODEL_NAME=turnike-9b-gate5-fp8; gate1 likewise
(scripts/activate_model.sh sets both).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping
from pydantic import BaseModel, ConfigDict


DEFAULT_MODEL_ID = "berkay123001/turnike-jev-9b-fp8"
DEFAULT_MODEL_NAME = "turnike-9b-gate8-r2-fp8"
MODEL_PATH_ENV = "TURNIKE_MODEL_PATH"
DEFAULT_MODEL_REVISION = "2a64ab565f7a744fa6dc8d4548509fd358d3319a"
MAX_TEXT_CHARS = 16000
MAX_QUESTIONS = 3
DEFAULT_MAX_BODY_BYTES = 65536
DEFAULT_RATE_LIMIT = 60
DEFAULT_RATE_WINDOW_S = 60.0
# POST /v1/score_batch (grounded receipts, gate/ground.py): items per request, request body, per-item
# text in UTF-8 bytes, forward passes per rate window per key (a batch costs items x passes per item)
# and the wall-clock budget of one batch.
DEFAULT_BATCH_MAX_ITEMS = 48
DEFAULT_BATCH_MAX_BODY_BYTES = 393216
BATCH_MAX_ITEM_BYTES = 16000
DEFAULT_BATCH_ITEM_RATE = 240
BATCH_HARD_MAX_ITEMS = 256  # schema ceiling (422); TURNIKE_BATCH_MAX_ITEMS is the operating cap (413)
DEFAULT_BATCH_MAX_SECONDS = 30.0
# /v1/decide reserve (security review M3): this many decides per rate window per key are admitted
# even when the key's shared request budget is spent by batches; more decides fall back to that budget.
DEFAULT_DECIDE_RESERVED = 30


def _parse_bool(value: str | bool | None, default: bool = True) -> bool:
    """Parse a boolean string environment variable."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    norm = value.strip().lower()
    if norm in ("1", "true", "yes", "on"):
        return True
    if norm in ("0", "false", "no", "off"):
        return False
    return default


def parse_keys(primary: str, extra: str) -> tuple[str, ...]:
    """TURNIKE_API_KEY first, then the comma/whitespace separated TURNIKE_API_KEYS; no blanks, no repeats."""
    keys = [primary.strip(), *(k.strip() for k in extra.replace(",", " ").split())]
    return tuple(dict.fromkeys(k for k in keys if k))


def resolve_model(src: Mapping[str, str]) -> tuple[str, str]:
    """Return (model source passed to Karar, model name reported by the server)."""
    explicit = src.get("TURNIKE_MODEL", "").strip()
    if explicit:
        return explicit, src.get("TURNIKE_MODEL_NAME", "").strip() or explicit
    local = src.get(MODEL_PATH_ENV, "").strip()
    if local and Path(local).expanduser().is_dir():
        return str(Path(local).expanduser()), src.get("TURNIKE_MODEL_NAME", "").strip() or DEFAULT_MODEL_NAME
    return DEFAULT_MODEL_ID, DEFAULT_MODEL_ID


class Settings(BaseModel):
    """Immutable configuration for the Turnike inference server."""

    model_config = ConfigDict(frozen=True)

    turnike_model: str = DEFAULT_MODEL_ID
    turnike_model_name: str = ""
    turnike_model_revision: str = DEFAULT_MODEL_REVISION
    turnike_api_key: str = ""
    turnike_api_keys: tuple[str, ...] = ()  # every accepted key (TURNIKE_API_KEY + TURNIKE_API_KEYS)
    turnike_device: str = "cuda"
    turnike_permutation_avg: bool = True
    turnike_fp8: bool = False
    use_fake_model: bool = False
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    rate_limit_max: int = DEFAULT_RATE_LIMIT
    rate_limit_window_s: float = DEFAULT_RATE_WINDOW_S
    batch_max_items: int = DEFAULT_BATCH_MAX_ITEMS
    batch_max_body_bytes: int = DEFAULT_BATCH_MAX_BODY_BYTES
    batch_item_rate: int = DEFAULT_BATCH_ITEM_RATE
    batch_max_seconds: float = DEFAULT_BATCH_MAX_SECONDS
    decide_reserved: int = DEFAULT_DECIDE_RESERVED
    experimental_pointer: bool = False  # server/pointer.py, report-only experiment
    warmup: bool = False  # one inference before the app is served (pre-builds FP8 kernels before readiness)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Construct Settings from environment variables.

        No API key at all (TURNIKE_API_KEY and TURNIKE_API_KEYS empty) refuses startup unless
        TURNIKE_FAKE_MODEL is enabled. Each key has its own rate budgets (server/http_guard.py).
        """
        src = env if env is not None else os.environ
        use_fake_model = _parse_bool(src.get("TURNIKE_FAKE_MODEL"), default=False)
        keys = parse_keys(src.get("TURNIKE_API_KEY", ""), src.get("TURNIKE_API_KEYS", ""))
        if not keys and not use_fake_model:
            raise ValueError("TURNIKE_API_KEY must be set unless TURNIKE_FAKE_MODEL=true")
        model_source, model_name = resolve_model(src)
        return cls(
            turnike_model=model_source,
            turnike_model_name=model_name,
            turnike_model_revision=src.get("TURNIKE_MODEL_REVISION", DEFAULT_MODEL_REVISION),
            turnike_api_key=keys[0] if keys else "",
            turnike_api_keys=keys,
            turnike_device=src.get("TURNIKE_DEVICE", "cuda"),
            turnike_permutation_avg=_parse_bool(src.get("TURNIKE_PERMUTATION_AVG"), default=True),
            turnike_fp8=_parse_bool(src.get("TURNIKE_FP8"), default=False),
            use_fake_model=use_fake_model,
            max_body_bytes=int(src.get("TURNIKE_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES)),
            rate_limit_max=int(src.get("TURNIKE_RATE_LIMIT", DEFAULT_RATE_LIMIT)),
            rate_limit_window_s=float(src.get("TURNIKE_RATE_WINDOW_S", DEFAULT_RATE_WINDOW_S)),
            batch_max_items=int(src.get("TURNIKE_BATCH_MAX_ITEMS", DEFAULT_BATCH_MAX_ITEMS)),
            batch_max_body_bytes=int(src.get("TURNIKE_BATCH_MAX_BODY_BYTES", DEFAULT_BATCH_MAX_BODY_BYTES)),
            batch_item_rate=int(src.get("TURNIKE_BATCH_ITEM_RATE", DEFAULT_BATCH_ITEM_RATE)),
            experimental_pointer=_parse_bool(src.get("TURNIKE_EXPERIMENTAL_POINTER"), default=False),
            warmup=_parse_bool(src.get("TURNIKE_WARMUP"), default=False),
            batch_max_seconds=float(src.get("TURNIKE_BATCH_MAX_SECONDS", DEFAULT_BATCH_MAX_SECONDS)),
            decide_reserved=max(0, int(src.get("TURNIKE_DECIDE_RESERVED", DEFAULT_DECIDE_RESERVED))),
        )._checked()

    def accepted_keys(self) -> tuple[str, ...]:
        """The keys the guard accepts: `turnike_api_keys`, else the single `turnike_api_key`."""
        return tuple(dict.fromkeys(k for k in (self.turnike_api_key, *self.turnike_api_keys) if k))

    def _checked(self) -> Settings:
        """A full batch with permutation averaging must fit the pass budget, or every batch would be 429."""
        if not 1 <= self.batch_max_items <= BATCH_HARD_MAX_ITEMS:
            raise ValueError(f"TURNIKE_BATCH_MAX_ITEMS must be 1..{BATCH_HARD_MAX_ITEMS}")
        if self.batch_item_rate < 2 * self.batch_max_items:
            raise ValueError("TURNIKE_BATCH_ITEM_RATE must be at least 2 x TURNIKE_BATCH_MAX_ITEMS")
        return self
