"""RunPod serverless worker for the Turnike model server. Not deployed.

A queue job's `input` is one call of the same FastAPI app as production (`server.app.create_app`):

    {"path": "/healthz"}
    {"path": "/v1/decide", "api_key": "...", "body": {"text": "...", "questions": {...}}}
    {"path": "/v1/score_batch", "api_key": "...", "body": {"items": [...]}}

The return value is `{"status": <http status>, "body": <json>}`. `api_key` is sent as
`X-Turnike-Key` and is never copied into the result. Omit `path` to call `/v1/decide`.

Settings match `scripts/serve_local.sh` for gate5: `TURNIKE_FP8=true`,
`TURNIKE_PERMUTATION_AVG=false`, weights from `TURNIKE_MODEL_PATH` (a RunPod network volume).
The public Hugging Face id is the baseline, and the worker refuses it unless
`TURNIKE_ALLOW_BASELINE=true`. `TURNIKE_FAKE_MODEL=true` skips the weights.

`runpod` is imported only when this file is executed, so tests can call `handler` without the SDK.

    python deploy/runpod/handler.py --smoke
"""
from __future__ import annotations

import os
import sys
import warnings
from pathlib import Path
from typing import Any, Mapping

# `python deploy/runpod/handler.py` puts this directory on sys.path, not the repository root.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

warnings.filterwarnings(
    "ignore",
    message="Using `httpx` with `starlette.testclient` is deprecated",
    category=UserWarning,
)

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from gate.questions import questions_for_stage
from server.app import create_app
from server.settings import DEFAULT_MODEL_ID, Settings

_ROUTES = {"/healthz": "GET", "/v1/decide": "POST", "/v1/score_batch": "POST"}
# One process, one loaded model. Rebinding this is the worker's cold start, not request state.
_APP: FastAPI | None = None


def _allow_baseline() -> bool:
    return os.environ.get("TURNIKE_ALLOW_BASELINE", "").strip().lower() in ("1", "true", "yes", "on")


def _refuse_untrained_baseline(cfg: Settings) -> None:
    """The policy is calibrated on gate5. The public Hub id is the untouched baseline."""
    if cfg.use_fake_model:
        return
    if cfg.turnike_model == DEFAULT_MODEL_ID and not _allow_baseline():
        raise RuntimeError(
            f"{DEFAULT_MODEL_ID} is the untouched baseline, not turnike-9b-gate5-fp8; "
            "set TURNIKE_MODEL_PATH to the gate5 directory on the network volume "
            "(deploy/runpod/README.md), or TURNIKE_ALLOW_BASELINE=true"
        )
    path = Path(cfg.turnike_model)
    if path.is_dir() and not (path / "config.json").is_file():
        raise RuntimeError(
            f"no checkpoint at {path} (config.json missing); mount the gate5 directory (deploy/runpod/README.md)"
        )


def get_app() -> FastAPI:
    """The production app, built on the first call. Tests call `reset_for_tests` first."""
    global _APP
    if _APP is None:
        cfg = Settings.from_env()
        _refuse_untrained_baseline(cfg)
        _APP = create_app(cfg)
    return _APP


def reset_for_tests() -> None:
    """Drop the cached app so the next call reads the current environment."""
    global _APP
    _APP = None


def _job_input(job: object) -> Mapping[str, Any]:
    if not isinstance(job, dict):
        raise ValueError("job must be an object")
    raw = job["input"] if "input" in job else job
    if not isinstance(raw, dict):
        raise ValueError("job input must be an object")
    return raw


def _route(raw: Mapping[str, Any]) -> tuple[str, str, dict[str, Any], str]:
    path = raw.get("path", "/v1/decide")
    if not isinstance(path, str) or path not in _ROUTES:
        raise ValueError("path must be /healthz, /v1/decide or /v1/score_batch")
    body = {} if raw.get("body") is None else raw.get("body")
    if not isinstance(body, dict):
        raise ValueError("body must be an object")
    api_key = raw.get("api_key", "")
    if not isinstance(api_key, str):
        raise ValueError("api_key must be a string")
    return path, _ROUTES[path], dict(body), api_key


def _json_body(response: httpx.Response) -> dict[str, Any]:
    try:
        parsed = response.json()
    except ValueError:
        return {"error": "non-json response"}
    return parsed if isinstance(parsed, dict) else {"detail": parsed}


def _dispatch(app: FastAPI, path: str, method: str, body: dict[str, Any], api_key: str) -> dict[str, Any]:
    """In-process call. TestClient, not a live socket: the worker has no public port of its own."""
    headers = {"X-Turnike-Key": api_key} if api_key else {}
    with TestClient(app) as client:
        response = client.get(path, headers=headers) if method == "GET" else client.post(
            path, json=body, headers=headers)
    return {"status": response.status_code, "body": _json_body(response)}


def handler(job: object) -> dict[str, Any]:
    """RunPod entrypoint: one Turnike HTTP call, in process."""
    try:
        path, method, body, api_key = _route(_job_input(job))
    except ValueError as exc:
        return {"status": 400, "body": {"error": str(exc)}}
    return _dispatch(get_app(), path, method, body, api_key)


def smoke() -> int:
    """Fake-model /healthz, one /v1/decide, and a rejected key. No GPU and no RunPod account."""
    os.environ["TURNIKE_FAKE_MODEL"] = "true"
    os.environ["TURNIKE_API_KEY"] = "smoke-key"
    os.environ["TURNIKE_DEVICE"] = "cpu"
    os.environ["TURNIKE_FP8"] = "false"
    os.environ["TURNIKE_PERMUTATION_AVG"] = "false"
    reset_for_tests()
    health = handler({"input": {"path": "/healthz"}})
    decided = handler({"input": {
        "api_key": "smoke-key",
        "body": {"text": "GOAL: smoke. Do not change any file.", "questions": questions_for_stage("entry")},
    }})
    denied = handler({"input": {
        "path": "/v1/decide",
        "api_key": "nope",
        "body": {"text": "GOAL: smoke. Do not change any file.", "questions": questions_for_stage("entry")},
    }})
    trust = (decided.get("body") or {}).get("raw", {}).get("instruction_trust", {})
    ok = (
        health.get("status") == 200
        and health.get("body", {}).get("model") == "fake"
        and decided.get("status") == 200
        and trust.get("clean", 0) > trust.get("suspicious", 1)
        and denied.get("status") == 401
        and "smoke-key" not in str(decided)
    )
    print("runpod handler smoke ok" if ok else f"runpod handler smoke failed {health.get('status')} {decided.get('status')} {denied.get('status')}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> None:
    """`--smoke` runs the local check. Otherwise load the model and start the RunPod worker."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--smoke"]:
        raise SystemExit(smoke())
    if args:
        raise SystemExit("usage: python deploy/runpod/handler.py [--smoke]")
    get_app()
    import runpod  # imported here so tests and --smoke do not need the SDK

    runpod.serverless.start({"handler": handler})


if __name__ == "__main__":
    main()
