# Turnike CLI image for the CI/CD component (templates/turnike.yml, docs/COMPONENT.md).
# The gate code and its four dependencies; no model, no torch (server/Dockerfile is the model server).
# Build from the repository root:
#   docker build -f component/Dockerfile --build-arg TURNIKE_REVISION="$(git rev-parse HEAD)" -t turnike-gate:dev .
FROM python:3.12-slim

ARG TURNIKE_REVISION=unknown
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TURNIKE_HOME=/opt/turnike \
    TURNIKE_GATE_REVISION=${TURNIKE_REVISION}

# git: the runner reads the policy from the merge request's target branch.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-gate.txt /opt/turnike/requirements-gate.txt
RUN pip install --no-cache-dir --root-user-action=ignore -r /opt/turnike/requirements-gate.txt

# The files ci/turnike-gate.sh takes from the target branch (git archive), the runner, and the policy of
# this release as a starting point for consumers (the gate itself reads the policy from the target branch).
COPY gate/ /opt/turnike/gate/
COPY server/__init__.py server/settings.py /opt/turnike/server/
COPY report/__init__.py report/sci.py /opt/turnike/report/
COPY component/turnike-component.sh /opt/turnike/component/turnike-component.sh
COPY turnike-policy.yml /opt/turnike/turnike-policy.yml
# Fails the build when a module the runner calls cannot be imported from these files alone.
RUN python -I -c "import sys; sys.path.insert(0, '/opt/turnike'); import gate.cli, gate.gitlab_context, gate.ci_receipt, gate.verify_revert, gate.approve_cli"

LABEL org.opencontainers.image.title="turnike-gate" \
      org.opencontainers.image.description="Turnike gate CLI for the GitLab CI/CD component" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.revision="${TURNIKE_REVISION}"

# No USER: a GitLab job writes decisions/ and turnike/ into the checkout the runner mounts and runs git
# there, and both need the checkout's owner. This is a short-lived CI job image, not a server.
WORKDIR /opt/turnike
