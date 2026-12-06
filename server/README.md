# Turnike Inference Server (`server/`)

FastAPI service wrapping the calibrated `Karar` decision model (id and revision: `server.settings`) with permutation averaging and NVML GPU energy telemetry.

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `TURNIKE_MODEL` | unset | Explicit Hugging Face repo ID or local path to model/adapter (wins over the two below) |
| `TURNIKE_MODEL_PATH` | unset | Local merged checkpoint `turnike-9b-gate8-r2-fp8` (e.g. `/path/to/turnike-9b-gate8-r2-fp8`); used when the directory exists, reported as `server.settings.DEFAULT_MODEL_NAME`, no download |
| — | `server.settings.DEFAULT_MODEL_ID` | Fallback Hugging Face id when neither is set or the local path is missing |
| `TURNIKE_MODEL_REVISION` | `server.settings.DEFAULT_MODEL_REVISION` | Fixed Hugging Face revision passed to `hf download --revision` |
| `TURNIKE_API_KEY` | required | Shared secret required in `X-Turnike-Key`. Empty key refuses startup unless `TURNIKE_FAKE_MODEL=true`, and every `/v1/decide` call is 401 |
| `TURNIKE_DEVICE` | `cuda` | Torch device (`cuda` or `cpu`) |
| `TURNIKE_FP8` | `false` | Passed through to `Karar(..., fp8=...)` |
| `TURNIKE_PERMUTATION_AVG` | `true` | Average forward and option-reversed passes |
| `TURNIKE_FAKE_MODEL` | `false` | Use the in-process fake model and report `model="fake"` |

## Running Locally

```bash
export TURNIKE_API_KEY="your-secret-key"
uvicorn server.app:create_app --factory --host 0.0.0.0 --port 8000
```

## Endpoints

- `GET /healthz` → `{"status": "ok", "model": "...", "device": "..."}`
- `POST /v1/decide` (requires `X-Turnike-Key` header) → single-pass calibrated option probabilities, latency (`ms`), and measured GPU energy (`energy_j`).


## Cut prompts and model identity (2026-10-20)

`POST /v1/decide` answers carry `truncated` (and every `/v1/score_batch` item does): true when the prompt exceeded
`MAKS_ISTEM_TOKEN` (4096) and `istem_kodla` cut the end of the text before scoring. The probabilities are then about
an input the model did not read in full; `gate/client.py` treats such an answer as unavailable and the gate fails
closed. The same client refuses an answer from another `model` than `TURNIKE_EXPECTED_MODEL` names, so a server that
fell back to the public baseline id never decides for a gate that expects the deployed model.
