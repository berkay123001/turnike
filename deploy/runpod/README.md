# Backup serving on RunPod (not deployed)

A scale-to-zero [RunPod](https://docs.runpod.io/serverless/workers/handler-functions) queue worker
for the same model server as `scripts/serve_local.sh`. It replaces `deploy/modal/` as the backup
recipe. Nothing here has been deployed yet.

The worker does not speak HTTP to the gate. Each job's `input` is one call, and the result is
`{"status", "body"}`. Pointing `TURNIKE_ENDPOINT` at a RunPod URL therefore needs a proxy that
turns `POST /v1/decide` into `POST /runsync`. The handler itself is ready and smoke-tested.

| Setting | Production (`scripts/serve_local.sh`) | This worker |
|---|---|---|
| Checkpoint | `TURNIKE_MODEL_PATH` (gate5 FP8 directory) | same, default `/runpod-volume/turnike-9b-gate5-fp8` |
| Reported name | `TURNIKE_MODEL_NAME=turnike-9b-gate5-fp8` | same |
| `TURNIKE_FP8` | `true` | `true` |
| `TURNIKE_PERMUTATION_AVG` | `false` | `false` |
| API key | `TURNIKE_API_KEY`, header `X-Turnike-Key` | same value, job field `api_key` |
| GPU | local RTX 5060 Ti (sm_120) | 24 GB Ada, for example L4 (sm_89). FP8 matmul needs sm_89+ |

The public Hugging Face id in `server/settings.py` is the baseline, not gate5. The worker refuses
to load it unless `TURNIKE_ALLOW_BASELINE=true`.

## Job

```json
{"input": {"path": "/v1/decide", "api_key": "<TURNIKE_API_KEY>", "body": {"text": "...", "questions": {"instruction_trust": {"clean": "...", "suspicious": "..."}}}}}
```

`path` is `/healthz`, `/v1/decide` (the default) or `/v1/score_batch`. A bad job returns
`{"status": 400, "body": {"error": "..."}}` and does not echo the key.

## Smoke test

No GPU, no RunPod account, no weights. The fake model answers in process:

```bash
python deploy/runpod/handler.py --smoke          # or: python -m deploy.runpod.handler --smoke
pytest tests/test_runpod_handler.py -q
```

## Deploy

Build from the repository root so the Dockerfile can see `gate/` and `server/`:

```bash
docker build -f deploy/runpod/Dockerfile -t turnike-runpod .
```

Put the gate5 directory on a network volume at `turnike-9b-gate5-fp8/config.json` (and the
safetensors). The image runs as uid 10001, so that directory must be readable by it
(`chmod -R a+rX`). Create a serverless endpoint from the image, attach the volume, and set
`TURNIKE_API_KEY`. Leave `TURNIKE_MODEL` unset: it would override `TURNIKE_MODEL_PATH`.

Pick a 24 GB Ada GPU. An Ampere GPU (A10, A10G, sm_86) cannot run the FP8 matmul; use a bf16
checkpoint and `TURNIKE_FP8=false` there. Min workers 0 scales to zero. A cold start loads about
12 GB and can outlast the CI client's retries, so warm the endpoint before a demo. The gate then
fails closed if the worker is down.
