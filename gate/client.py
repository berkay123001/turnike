"""HTTP client for querying the Turnike inference server."""
from __future__ import annotations

from typing import Any, Callable
import os
import time
from urllib.parse import urlparse
import httpx


class GateUnavailable(RuntimeError):
    """Raised when the Turnike inference server cannot be reached or returns an error."""


_BACKOFF_BASE_S = 0.1
# A 429 is the server's per-key rate window (60 s): wait this long per attempt before trying again, so a burst of
# grounding batches or parallel MR pipelines does not turn a transient budget into a fail-closed decision.
RATE_LIMIT_WAIT_S = 15.0
# The model the server must answer as (its `model` field), e.g. turnike-9b-gate5-fp8. Unset = any model is accepted.
# A server that fell back to the public baseline, or a candidate swapped in for a measurement, answers with another
# id; with the name set, such an answer is a GateUnavailable and the gate fails closed (external audit 2026-10-20).
EXPECTED_MODEL_ENV = "TURNIKE_EXPECTED_MODEL"
BATCH_TIMEOUT_S = 120.0  # a 48-item batch runs ~48 forward passes back to back on the server
_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1"})


def _normalize_endpoint(endpoint: str) -> str:
    """Allow HTTPS, plus HTTP only for localhost. Never echo the URL back."""
    parsed = urlparse(endpoint)
    host = (parsed.hostname or "").lower()
    local_http = parsed.scheme == "http" and host in _LOCAL_HTTP_HOSTS
    if parsed.scheme == "https" or local_http:
        return endpoint.rstrip("/")
    raise GateUnavailable("HTTPS is required")


class TurnikeClient:
    """Synchronous HTTP client for the Turnike /v1/decide endpoint with retries."""

    def __init__(
        self,
        endpoint: str,
        api_key: str = "",
        timeout: float = 15.0,
        retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        sleeper: Callable[[float], None] | None = None,
        expected_model: str | None = None,
    ) -> None:
        """Initialize client with base endpoint URL, API key, timeout, and retry count."""
        self.endpoint = _normalize_endpoint(endpoint)
        self.api_key = api_key
        self.timeout = timeout
        self.retries = max(0, int(retries))
        self._transport = transport
        self._sleep = sleeper or time.sleep
        self.expected_model = (expected_model if expected_model is not None
                               else os.environ.get(EXPECTED_MODEL_ENV, "").strip() or None)

    def decide(
        self,
        text: str,
        questions: dict[str, dict[str, str]],
        permutation_avg: bool | None = None,
    ) -> dict[str, Any]:
        """Call POST /v1/decide and return the parsed JSON response dict.

        Retries up to `self.retries` times on transport errors or 5xx responses.
        4xx responses are not retried. Raises GateUnavailable without the URL,
        API key, or response body.
        """
        return self._call("/v1/decide", _payload(text, questions, permutation_avg), self.timeout,
                          lambda response: _checked(_parse_success(response), self.expected_model))

    def score_batch(
        self,
        items: list[dict[str, Any]],
        permutation_avg: bool | None = None,
        timeout: float = BATCH_TIMEOUT_S,
    ) -> dict[str, Any]:
        """Call POST /v1/score_batch (`items`: [{id, text, questions}]) and return the parsed response.

        Same retry and error rules as `decide`. A server without the endpoint answers 404 or 405, which
        raises GateUnavailable("HTTP 404"/"HTTP 405"); callers treat that as "grounding unsupported".
        """
        body: dict[str, Any] = {"items": items}
        if permutation_avg is not None:
            body["permutation_avg"] = permutation_avg
        return self._call("/v1/score_batch", body, timeout,
                          lambda response: _checked(_parse_batch(response), self.expected_model))

    def _call(self, path: str, payload: dict[str, Any], timeout: float,
              parse: Callable[[httpx.Response], dict[str, Any]]) -> dict[str, Any]:
        last_status: int | None = None
        for attempt in range(self.retries + 1):
            status, data = self._post(payload, path, timeout, parse)
            if data is not None:
                return data
            if status == 429:  # rate window spent: retry after a wait, like a 5xx but slower
                last_status = status
                if attempt >= self.retries:
                    break
                self._sleep(RATE_LIMIT_WAIT_S * (attempt + 1))
                continue
            if status is not None and 400 <= status < 500:
                raise GateUnavailable(f"HTTP {status}")
            last_status = status or last_status
            if attempt >= self.retries:
                break
            self._sleep(_BACKOFF_BASE_S * (2 ** attempt))
        if last_status is not None:
            raise GateUnavailable(f"HTTP {last_status}")
        raise GateUnavailable("Turnike server unavailable")

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["X-Turnike-Key"] = self.api_key  # the server's own check
            headers["x-api-key"] = self.api_key  # standard API-key header for reverse proxies and gateways
        return headers

    def _post(self, payload: dict[str, Any], path: str, timeout: float,
              parse: Callable[[httpx.Response], dict[str, Any]]) -> tuple[int | None, dict[str, Any] | None]:
        try:
            with httpx.Client(timeout=timeout, transport=self._transport) as client:
                response = client.post(f"{self.endpoint}{path}", json=payload, headers=self._headers())
        except httpx.HTTPError:
            return None, None
        if response.status_code == 200:
            return 200, parse(response)
        return response.status_code, None


def _payload(
    text: str,
    questions: dict[str, dict[str, str]],
    permutation_avg: bool | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"text": text, "questions": questions}
    if permutation_avg is not None:
        body["permutation_avg"] = permutation_avg
    return body


def _checked(data: dict[str, Any], expected_model: str | None) -> dict[str, Any]:
    """A 200 answer the gate may use: from the expected model (when one is named) and about an input the model read
    in full. A cut prompt (`truncated`, per item in a batch) or another model is GateUnavailable: fail closed."""
    model = str(data.get("model") or "")
    if expected_model is not None and model != expected_model:
        raise GateUnavailable(f"model mismatch: the server answers as {model or 'unknown'!r}, expected {expected_model!r}")
    cut = [str(item.get("id") or "?") for item in data.get("items") or () if isinstance(item, dict) and item.get("truncated")]
    if data.get("truncated") is True or cut:
        raise GateUnavailable("input cut by the server before scoring" + (f" (items {', '.join(cut[:5])})" if cut else ""))
    return data


def _parse_success(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        raise GateUnavailable("invalid response") from None
    if not isinstance(data, dict) or "raw" not in data:
        raise GateUnavailable("invalid response")
    return data


def _parse_batch(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        raise GateUnavailable("invalid response") from None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise GateUnavailable("invalid response")
    return data
