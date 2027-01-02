# Stateless background indexing worker image for eidos-factory (CNT-WORKER-INDEXER, health/metrics port 8083).
# Contains git + plain eidos-ai==1.4.0 in an isolated /opt/eidos tool venv with zero ONNX/ML weights or LLM SDKs.
FROM python:3.15-slim-bookworm

ARG UV_VERSION=0.13.13

RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home --shell /bin/bash factory \
    && mkdir -p /opt/eidos/bin /opt/eidos/uv-tools /work

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY packages/factory-core/pyproject.toml packages/factory-core/pyproject.toml
COPY apps/api-index/pyproject.toml apps/api-index/pyproject.toml
COPY apps/svc-embed/pyproject.toml apps/svc-embed/pyproject.toml
COPY apps/worker-indexer/pyproject.toml apps/worker-indexer/pyproject.toml

ENV UV_NO_CACHE=1 \
    UV_TOOL_DIR="/opt/eidos/uv-tools" \
    UV_TOOL_BIN_DIR="/opt/eidos/bin" \
    INDEXER_WORK_DIR="/work" \
    HF_HUB_OFFLINE="1" \
    EIDOS_NO_UPDATE_CHECK="1" \
    PATH="/app/.venv/bin:/opt/eidos/bin:${PATH}"

RUN set -eu; \
    pip install --no-cache-dir "uv==${UV_VERSION}"; \
    uv sync --locked --no-dev --no-editable --no-cache --no-install-workspace --package eidos-factory-worker-indexer; \
    uv tool install "eidos-ai==1.4.0"

COPY packages/factory-core/src packages/factory-core/src
COPY apps/worker-indexer/src apps/worker-indexer/src
COPY apps/worker-indexer/alembic apps/worker-indexer/alembic
COPY apps/worker-indexer/scripts/migrate.sh apps/worker-indexer/scripts/migrate.sh

RUN set -eu; \
    uv sync --locked --no-dev --no-editable --no-cache --package eidos-factory-worker-indexer; \
    chmod +x /app/apps/worker-indexer/scripts/migrate.sh; \
    chown -R root:root /app /opt/eidos; \
    chmod -R a+rX,go-w /app /opt/eidos; \
    chown -R 1000:1000 /home/factory /work

USER 1000:1000
ENV HOME="/home/factory"

EXPOSE 8083
CMD ["python", "-m", "worker_indexer", "--host", "0.0.0.0", "--port", "8083"]
