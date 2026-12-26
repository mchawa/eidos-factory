# Control-plane image for eidos-factory DB-free multi-repo index snapshot & embedding service (CNT-FACTORY-INDEX-SERVICE, port 8081).
# Contains zero LLM SDKs in the Python workspace (POL-ZERO-LLM-SDKS) and zero coding-agent harness binaries.
# eidos-ai[semantic] is installed in an isolated tool venv under /opt/eidos so mounting writable emptyDir/tmpfs at /home/factory never shadows it.
FROM python:3.14-slim-bookworm

ARG UV_VERSION=0.13.13

RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home --shell /bin/bash factory \
    && mkdir -p /opt/eidos/bin /opt/eidos/uv-tools /snapshots /models

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY packages/factory-core/pyproject.toml packages/factory-core/pyproject.toml
COPY apps/intake/pyproject.toml apps/intake/pyproject.toml
COPY apps/index-service/pyproject.toml apps/index-service/pyproject.toml
COPY apps/console-api/pyproject.toml apps/console-api/pyproject.toml
COPY apps/worker/pyproject.toml apps/worker/pyproject.toml
COPY packages/factory-core/src packages/factory-core/src
COPY apps/index-service/src apps/index-service/src

ENV UV_NO_CACHE=1
RUN set -eu; \
    pip install --no-cache-dir "uv==${UV_VERSION}"; \
    uv sync --frozen --no-dev --no-editable --no-cache --package eidos-factory-index-service; \
    chown -R 1000:1000 /app /home/factory /opt/eidos /snapshots /models

USER 1000:1000
ENV HOME="/home/factory" \
    UV_TOOL_DIR="/opt/eidos/uv-tools" \
    UV_TOOL_BIN_DIR="/opt/eidos/bin" \
    EIDOS_SEMANTIC_MODEL_DIR="/models" \
    PATH="/app/.venv/bin:/opt/eidos/bin:${PATH}"

RUN uv tool install "eidos-ai[semantic]==1.2.0"

EXPOSE 8081
CMD ["eidos-factory", "serve-index", "--snapshot-dir", "/snapshots", "--model-dir", "/models", "--host", "0.0.0.0", "--port", "8081"]
