"""ASGI guard that authenticates (deny by default) and limits requests before the body is parsed."""
from __future__ import annotations

import hmac
import json
import threading
import time
from typing import Any, Callable

from fastapi import HTTPException, status

from server.pointer import POINTER_PATH
from server.settings import Settings

DECIDE_PATH = "/v1/decide"
BATCH_PATH = "/v1/score_batch"
OPEN_PATHS = frozenset({"/healthz", "/health"})  # /health: alias for /healthz for reverse proxies and health checks


class RateLimiter:
    """Fixed-window counter keyed by API key. Timestamps are stored immutably."""

    def __init__(
        self,
        max_requests: int,
        window_s: float,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._max = max_requests
        self._window = window_s
        self._clock = clock or time.monotonic
        self._hits: dict[str, tuple[float, ...]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, cost: int = 1) -> bool:
        """Return True when `cost` more hits keep this key inside its window budget (and record them)."""
        now = self._clock()
        with self._lock:
            recent = tuple(stamp for stamp in self._hits.get(key, ()) if now - stamp < self._window)
            if len(recent) + max(1, cost) > self._max:
                self._hits = {**self._hits, key: recent}
                return False
            self._hits = {**self._hits, key: recent + (now,) * max(1, cost)}
            return True


def key_id(accepted: tuple[str, ...], provided: str | None) -> str | None:
    """Bucket id ("k0", "k1", ...) of the matching key, or None. Every key is compared with
    hmac.compare_digest (no early exit); an empty key list or an empty header never matches. The id,
    not the key, keys the rate limiters, so no secret is kept as a dict key."""
    given = (provided or "").encode("utf-8")
    found: str | None = None
    for index, key in enumerate(accepted):
        if key and hmac.compare_digest(given, key.encode("utf-8")) and found is None:
            found = f"k{index}"
    return found if given else None


def _verify_api_key(accepted: tuple[str, ...], provided_key: str | None) -> str:
    """The caller's bucket id; 401 when the header matches no accepted key."""
    found = key_id(accepted, provided_key)
    if found is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing API key")
    return found


def _header(scope: dict[str, Any], name: bytes) -> str | None:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _body_size_ok(raw_length: str | None, limit: int) -> bool:
    if raw_length is None:
        return False
    try:
        size = int(raw_length)
    except ValueError:
        return False
    return 0 <= size <= limit


async def _send_json(send: Callable[..., Any], status_code: int, payload: dict[str, str]) -> None:
    body = json.dumps(payload).encode("utf-8")
    await send({
        "type": "http.response.start",
        "status": status_code,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
    })
    await send({"type": "http.response.body", "body": body})


class DecideGuard:
    """Authenticate, rate-limit, and cap Content-Length before FastAPI parses JSON. Deny by default.

    Every HTTP path except GET /healthz needs a valid key in X-Turnike-Key or x-api-key (TURNIKE_API_KEY or one
    of TURNIKE_API_KEYS); unknown paths get the app's 404 only after auth. Each key has its own budgets.
    POST /v1/decide is admitted from a per-key decide reserve (`decide_reserved` per window) first and
    from the key's shared request budget only when the reserve is spent, so batches can never push a
    CI decide into 429. /v1/score_batch and the pointer experiment use the shared budget; the batch
    endpoint additionally charges its forward passes against a separate pass limiter (server/batch.py).
    Body caps: /v1/decide and the pointer `max_body_bytes`, /v1/score_batch `batch_max_body_bytes`.
    """

    def __init__(self, app: Any, settings: Settings, limiter: RateLimiter,
                 decide_limiter: RateLimiter | None = None) -> None:
        self.app = app
        self._settings = settings
        self._keys = settings.accepted_keys()
        self._limiter = limiter
        self._decide = decide_limiter or RateLimiter(settings.decide_reserved, settings.rate_limit_window_s)
        self._caps = {DECIDE_PATH: settings.max_body_bytes, BATCH_PATH: settings.batch_max_body_bytes,
                      POINTER_PATH: settings.max_body_bytes}

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        kind = scope.get("type")
        if kind == "lifespan" or (kind == "http" and scope.get("path") in OPEN_PATHS):
            await self.app(scope, receive, send)
            return
        if kind != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        if await self._admit(scope, send):
            await self.app(scope, receive, send)

    def _charge(self, path: str, bucket: str) -> bool:
        if path == DECIDE_PATH and self._decide.allow(bucket):
            return True
        return self._limiter.allow(bucket)

    async def _admit(self, scope: dict[str, Any], send: Any) -> bool:
        path = str(scope.get("path"))
        try:
            # Accept either X-Turnike-Key (Turnike's own header) or the standard x-api-key header
            # (or both with the same value), so callers behind standard HTTP proxies work unchanged.
            bucket = _verify_api_key(self._keys, _header(scope, b"x-turnike-key") or _header(scope, b"x-api-key"))
        except HTTPException as exc:
            await _send_json(send, exc.status_code, {"detail": str(exc.detail)})
            return False
        if not self._charge(path, bucket):
            await _send_json(send, status.HTTP_429_TOO_MANY_REQUESTS, {"detail": "Rate limit exceeded"})
            return False
        if path in self._caps and not _body_size_ok(_header(scope, b"content-length"), self._caps[path]):
            await _send_json(send, status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, {"detail": "Request body too large"})
            return False
        return True
