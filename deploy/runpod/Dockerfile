FROM pytorch/pytorch:2.11.0-cuda12.8-cudnn9-runtime

# Queue worker. RunPod mounts a network volume at /runpod-volume before the process starts.
# The image runs as uid 10001, so the checkpoint on that volume must be readable by it.
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app \
    TURNIKE_DEVICE=cuda \
    TURNIKE_FP8=true \
    TURNIKE_PERMUTATION_AVG=false \
    TURNIKE_MODEL_PATH=/runpod-volume/turnike-9b-gate5-fp8 \
    TURNIKE_MODEL_NAME=turnike-9b-gate5-fp8 \
    HF_HOME=/cache/huggingface

WORKDIR /app

COPY requirements-server.txt /tmp/requirements-server.txt
RUN pip install --no-cache-dir -r /tmp/requirements-server.txt "httpx==0.28.1" "runpod==1.12.0" \
    && useradd --system --create-home --uid 10001 --user-group turnike \
    && mkdir -p /cache/huggingface \
    && chown -R turnike:turnike /cache /app

COPY gate/ /app/gate/
COPY server/ /app/server/
COPY deploy/__init__.py /app/deploy/__init__.py
COPY deploy/runpod/__init__.py /app/deploy/runpod/__init__.py
COPY deploy/runpod/handler.py /app/deploy/runpod/handler.py

USER turnike
CMD ["python", "-m", "deploy.runpod.handler"]
