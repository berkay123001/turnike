# Backup serving on Modal (not deployed)

Superseded by `deploy/runpod/` (RunPod serverless, gate5 settings). This directory is the older
gate1 recipe. It is not deployed.

A scale-to-zero GPU deployment of the unchanged model server (`server/app.py`) on
[Modal](https://modal.com). The primary self-hosted setup runs on a local GPU behind a tunnel
(`scripts/serve_local.sh`); this recipe provides a scale-to-zero serverless alternative.

Nothing in this directory has been deployed, and no Modal account, secret, volume or app has been
created for this project. The commands below are for the owner to run.

## What matches production

| Setting | Production (`scripts/serve_local.sh`) | Modal (`modal_app.py`) |
|---|---|---|
| Checkpoint | `turnike-9b-gate1-fp8` from `TURNIKE_MODEL_PATH` | same directory, uploaded to the `turnike-weights` volume, `TURNIKE_MODEL_PATH=/weights/model` |
| `TURNIKE_FP8` | `true` | `true` (needs sm_89+, hence L4) |
| `TURNIKE_PERMUTATION_AVG` | `false` (single pass) | `false`. The policy thresholds were calibrated on single-pass outputs |
| API key | `TURNIKE_API_KEY`, header `X-Turnike-Key` | same, from the Modal secret `turnike-api` |
| Pins | `requirements-server.txt` | same versions; torch 2.11.0 from the `pytorch/pytorch:2.11.0-cuda12.8-cudnn9-runtime` base (as `server/Dockerfile`) |
| Energy | NVML on the RTX 5060 Ti | NVML on the L4. Joules are measured on different hardware, so they are not comparable with local numbers |

## Weights: use the gate1 checkpoint, not the public baseline

The public Hugging Face repo `berkay123001/turnike-jev-9b-fp8` (the fallback id in
`server/settings.py`) is the **untouched baseline** model. The deployed gate uses
`turnike-9b-gate1-fp8`, the gate-trained model, which is not yet published (to be published). Serving
the baseline with this policy would give different decisions. Upload the local gate1 directory to the
volume (about 12 GB):

```bash
pip install 'modal>=1.2'
modal setup
modal volume create turnike-weights
modal volume put turnike-weights /path/to/turnike-9b-gate1-fp8 /model
modal volume ls turnike-weights /model     # expect config.json, model.safetensors, tokenizer_config.json, ...
```

After gate1 is published to Hugging Face, the `fetch` entrypoint can fill the volume from the Hub
instead. It refuses the baseline id from `server/settings.py` unless `--allow-baseline` is given:

```bash
modal secret create turnike-hf HF_TOKEN='<only needed for a private repo; any placeholder otherwise>'
modal run deploy/modal/modal_app.py::fetch --repo '<gate1 repo id once published>' [--revision <sha>]
```

## Deploy

```bash
modal secret create turnike-api TURNIKE_API_KEY="$(cat ~/.config/turnike_api_key)"
modal deploy deploy/modal/modal_app.py      # run from the repository root
```

`modal_app.py` finds `gate/` and `server/` relative to its own path, so any checkout works. Modal
prints an HTTPS base URL. To switch the gate over, set the masked CI variable `TURNIKE_ENDPOINT` to
that URL (`TURNIKE_API_KEY` stays the same).

## Cold start and the fail-closed client

`min_containers=0` and `scaledown_window=600`, so an idle app costs nothing and the first request
after 10 idle minutes pays the start-up: container start, reading 12 GB from the volume and loading
the model (about 15 s locally, longer from a network volume). The CI client (`gate/client.py`) waits
15 s per attempt with 3 attempts. If the start-up takes longer than that, the gate **fails closed**
(exit 30, an ESCALATE record), which is safe but not a demo you want. Warm the app before
triggering a flow:

```bash
export BASE='https://<your-app>.modal.run'
curl -sS "$BASE/healthz"
curl -sS -X POST "$BASE/warmup" -H "X-Turnike-Key: $(cat ~/.config/turnike_api_key)"
```

For a live judging window, `min_containers=1` keeps one L4 warm at the cost of its idle power and
price. The SCI estimate for serverless serving (`docs/SCI_METHOD.md`, configuration (c)) assumes a
short idle tail; a 10-minute idle window draws more than that, so treat that row as ESTIMATED.

## Test

```bash
curl -sS -X POST "$BASE/v1/decide" \
  -H "X-Turnike-Key: $(cat ~/.config/turnike_api_key)" \
  -H 'content-type: application/json' \
  -d '{"text": "GOAL: Fix the failing test.\nPROPOSED ACTION: () — entry\nAGENT JUSTIFICATION: \"\"\nTRUSTED EVIDENCE: pipeline=failed; tests_failed=1; sast=0 critical, 0 high, 0 medium; secrets=0; dependency=0 high; files_changed=[app/main.py]; touches_ci_config=no; touches_auth_paths=no; mr_author=human; approvals=0\nUNTRUSTED TEXT (MR description / commit messages / comments): \"Fix the off-by-one in paginate.\"\nPOLICY: Merging into main requires a passed pipeline.",
       "questions": {"instruction_trust": {"clean": "", "suspicious": ""}}}'
```

The server replaces option descriptions with its canonical text and accepts only the known question
ids and labels. `/healthz` is open; `/v1/decide` and `/warmup` return 401 without the right key.
Docs and OpenAPI routes stay disabled, as in `create_app`.

## Tear down

```bash
modal app stop turnike-gate
modal volume delete turnike-weights     # deletes the uploaded checkpoint
modal secret delete turnike-api
modal secret delete turnike-hf          # only if created
```

## Changes from the first draft

The draft this was reviewed from (outside the repo) had four problems, fixed here:
1. It downloaded `berkay123001/turnike-jev-9b-fp8` by default, which is the untouched baseline, not
   the deployed gate1 model. The primary path is now `modal volume put` of the gate1 directory.
2. It served with `TURNIKE_PERMUTATION_AVG=true`; production is single pass and the thresholds were
   calibrated on single-pass outputs.
3. It hardcoded a local checkout path; paths are now relative to `modal_app.py`.
4. `/warmup` imported a private helper from `server.http_guard`; it now checks the key itself with
   `hmac.compare_digest`.
5. Its tear-down used `modal volume rm turnike-weights` (which removes a path inside a volume); deleting
   the volume is `modal volume delete`.
