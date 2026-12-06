FROM pytorch/pytorch:2.11.0-cuda12.8-cudnn9-runtime

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TURNIKE_DEVICE="cuda" \
    TURNIKE_PERMUTATION_AVG="true" \
    TURNIKE_FP8="true" \
    HF_HOME="/cache/huggingface"

WORKDIR /app

COPY requirements-server.txt /tmp/requirements-server.txt
RUN pip install --no-cache-dir -r /tmp/requirements-server.txt

COPY gate/ /app/gate/
COPY server/ /app/server/

RUN useradd --system --create-home --uid 10001 --user-group turnike \
    && mkdir -p /cache/huggingface \
    && chown -R turnike:turnike /cache /app

VOLUME ["/cache"]
EXPOSE 8000
USER turnike

# Model id and revision come from server.settings. Weights download at start into /cache.
CMD ["python", "-m", "server.entrypoint"]
