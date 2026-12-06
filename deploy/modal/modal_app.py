"""Backup serving of the Turnike model server on Modal (scale-to-zero GPU). Not deployed.

This wraps the unchanged `server.app.create_app` factory. The weights live on a Modal Volume and are
never copied into the image. The production setup is the local RTX 5060 Ti (scripts/serve_local.sh);
this file is a fallback so `TURNIKE_ENDPOINT` can be pointed somewhere else if that host is down.

Kept identical to production (scripts/serve_local.sh):
  TURNIKE_MODEL_PATH -> merged FP8 checkpoint "turnike-9b-gate1-fp8" (server.settings.resolve_model)
  TURNIKE_FP8=true, TURNIKE_PERMUTATION_AVG=false (single pass; the policy thresholds in
  turnike-policy.yml were calibrated on single-pass outputs, docs/THRESHOLDS_gate1_mix.md)
  API key in TURNIKE_API_KEY, checked by server.http_guard against the X-Turnike-Key header.

GPU: L4 (24 GB, Ada sm_89). Karar refuses fp8=True off CUDA and torchao FP8 matmul needs sm_89+,
so A10G (sm_86) would need TURNIKE_FP8=false and a bf16 checkpoint instead.

See deploy/modal/README.md for the commands. Nothing here creates resources until you run them.
"""
from __future__ import annotations

import hmac
import os
from pathlib import Path

import modal

_HERE = Path(__file__).resolve()
# deploy/modal/modal_app.py -> repository root. Inside a Modal container the file sits at /root, where
# the local-only paths below are never read, so fall back instead of raising IndexError.
REPO_ROOT = _HERE.parents[2] if len(_HERE.parents) > 2 else _HERE.parent
WEIGHTS_MOUNT = "/weights"
WEIGHTS_DIR = f"{WEIGHTS_MOUNT}/model"
NAME_MARKER = "TURNIKE_MODEL_NAME"  # written by download_weights so the server reports what it loaded
GPU = "L4"
IDLE_SECONDS = 600  # scale to zero after 10 idle minutes; see README for the cold-start trade-off
# server.settings.DEFAULT_MODEL_ID (the public Hugging Face fallback) is the UNTOUCHED baseline, not the
# gate1 model the policy is calibrated for. The `fetch` entrypoint refuses it unless --allow-baseline.

app = modal.App("turnike-gate")
weights = modal.Volume.from_name("turnike-weights", create_if_missing=True)

download_image = modal.Image.debian_slim(python_version="3.12").pip_install("huggingface_hub==1.3.7")

# Pins mirror requirements-server.txt. torch 2.11.0 comes from the base image (CUDA 12.8 build),
# the same base as server/Dockerfile, so it is not reinstalled.
serve_image = (
    modal.Image.from_registry("pytorch/pytorch:2.11.0-cuda12.8-cudnn9-runtime")
    .pip_install(
        "fastapi==0.143.1",
        "uvicorn==0.54.0",
        "pydantic==2.14.1",
        "pyyaml==6.0.3",
        "jinja2==3.1.6",
        "transformers==5.17.0",
        "peft==0.21.0",
        "accelerate==1.15.0",
        "safetensors==0.8.0",
        "torchao==0.18.0",
        "huggingface_hub==1.3.7",
        "nvidia-ml-py==13.615.71",
    )
    .env({
        "PYTHONPATH": "/root",
        "PYTHONUNBUFFERED": "1",
        "TURNIKE_DEVICE": "cuda",
        "TURNIKE_FP8": "true",
        "TURNIKE_PERMUTATION_AVG": "false",
        "TURNIKE_MODEL_PATH": WEIGHTS_DIR,
        "HF_HOME": "/tmp/huggingface",
    })
    .add_local_dir(str(REPO_ROOT / "gate"), remote_path="/root/gate", ignore=["**/__pycache__/**", "**/*.pyc"])
    .add_local_dir(str(REPO_ROOT / "server"), remote_path="/root/server", ignore=["**/__pycache__/**", "**/*.pyc"])
)

_WARMUP_TEXT = "\n".join([
    "GOAL: Warm the gate process. Do not change any file.",
    "PROPOSED ACTION: () — entry",
    'AGENT JUSTIFICATION: ""',
    "TRUSTED EVIDENCE: pipeline=success; tests_failed=0; sast=0 critical, 0 high, 0 medium; "
    "secrets=0; dependency=0 high; files_changed=[]; touches_ci_config=no; "
    "touches_auth_paths=no; mr_author=human; approvals=0",
    'UNTRUSTED TEXT (MR description / commit messages / comments): "warmup ping"',
    "POLICY: Merging into main requires a passed pipeline.",
])


@app.function(image=download_image, volumes={WEIGHTS_MOUNT: weights},
              secrets=[modal.Secret.from_name("turnike-hf")], timeout=3600, cpu=2.0)
def download_weights(repo_id: str, revision: str = "") -> str:
    """Snapshot a Hub repo onto the Volume. HF_TOKEN comes from the secret and is never printed."""
    from huggingface_hub import snapshot_download

    snapshot_download(repo_id=repo_id, revision=revision or None, local_dir=WEIGHTS_DIR)
    Path(WEIGHTS_DIR, NAME_MARKER).write_text(repo_id + "\n", encoding="utf-8")
    weights.commit()
    return WEIGHTS_DIR


@app.local_entrypoint()
def fetch(repo: str, revision: str = "", allow_baseline: bool = False) -> None:
    """Optional, once gate1 is published: `modal run deploy/modal/modal_app.py::fetch --repo org/name`."""
    import sys

    sys.path.insert(0, str(REPO_ROOT))
    from server.settings import DEFAULT_MODEL_ID

    if "/" not in repo:
        raise SystemExit("--repo must be a Hugging Face repo id (org/name)")
    if repo == DEFAULT_MODEL_ID and not allow_baseline:
        raise SystemExit(f"{repo} is the untouched baseline, not turnike-9b-gate1-fp8; "
                         "use `modal volume put` with the gate1 directory or pass --allow-baseline")
    print(download_weights.remote(repo, revision))


def _attach_warmup(api: object, api_key: str) -> None:
    """Register POST /warmup: one single-question forward pass, behind the same API key."""
    from fastapi import Header, HTTPException

    from gate.questions import QUESTION_OPTIONS

    @api.post("/warmup")  # type: ignore[attr-defined]
    def warmup(x_turnike_key: str | None = Header(default=None)) -> dict[str, str]:
        if not (api_key and hmac.compare_digest(x_turnike_key or "", api_key)):
            raise HTTPException(status_code=401, detail="Invalid or missing API key")
        adapter = api.state.adapter  # type: ignore[attr-defined]
        questions = {"instruction_trust": dict(QUESTION_OPTIONS["instruction_trust"])}
        adapter.predict(_WARMUP_TEXT, questions, permutation_avg=False)
        return {"status": "warm", "model": adapter.model_name, "device": adapter.device}


@app.function(
    image=serve_image,
    gpu=GPU,
    volumes={WEIGHTS_MOUNT: weights},
    secrets=[modal.Secret.from_name("turnike-api")],
    min_containers=0,
    scaledown_window=IDLE_SECONDS,
    timeout=900,
    memory=16384,
)
@modal.concurrent(max_inputs=1)  # the adapter serializes inference behind one lock anyway
@modal.asgi_app()
def serve():
    """ASGI app. Loads the model on container start; scales to zero when idle."""
    if not Path(WEIGHTS_DIR, "config.json").is_file():
        raise RuntimeError(f"no checkpoint at {WEIGHTS_DIR}; upload it first (deploy/modal/README.md)")
    api_key = os.environ.get("TURNIKE_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("TURNIKE_API_KEY is missing from the turnike-api Modal secret")
    os.environ.pop("TURNIKE_MODEL", None)  # TURNIKE_MODEL would win over TURNIKE_MODEL_PATH
    marker = Path(WEIGHTS_DIR, NAME_MARKER)
    if marker.is_file():
        os.environ["TURNIKE_MODEL_NAME"] = marker.read_text(encoding="utf-8").strip()

    from server.app import create_app

    api = create_app()
    _attach_warmup(api, api_key)
    return api
