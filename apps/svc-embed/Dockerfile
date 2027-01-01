# Stateless DB-free warm Harrier ONNX embedding pool image (CNT-SVC-EMBED, port 8082).
# Contains zero LLM/ML/ONNX SDKs in the Python workspace (POL-ZERO-LLM-SDKS) and zero git/PostgreSQL dependencies.
# eidos-ai[semantic]==1.4.0 is installed in an isolated tool venv under /opt/eidos after USER 1000:1000 so
# mounting writable emptyDir/tmpfs at /home/factory never shadows the tool environment.
FROM python:3.14-slim-bookworm

ARG UV_VERSION=0.13.13

RUN useradd --uid 1000 --create-home --shell /bin/bash factory \
    && mkdir -p /opt/eidos/bin /opt/eidos/uv-tools /models /staging

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY packages/factory-core/pyproject.toml packages/factory-core/pyproject.toml
COPY apps/api-index/pyproject.toml apps/api-index/pyproject.toml
COPY apps/svc-embed/pyproject.toml apps/svc-embed/pyproject.toml
COPY apps/worker-indexer/pyproject.toml apps/worker-indexer/pyproject.toml
COPY packages/factory-core/src packages/factory-core/src
COPY apps/svc-embed/src apps/svc-embed/src
COPY apps/svc-embed/openapi.yaml apps/svc-embed/openapi.yaml

ENV UV_NO_CACHE=1
RUN set -eu; \
    pip install --no-cache-dir "uv==${UV_VERSION}"; \
    uv sync --frozen --no-dev --no-editable --no-cache --package eidos-factory-svc-embed; \
    chown -R 1000:1000 /app /home/factory /opt/eidos /models /staging

USER 1000:1000
ENV HOME="/home/factory" \
    UV_TOOL_DIR="/opt/eidos/uv-tools" \
    UV_TOOL_BIN_DIR="/opt/eidos/bin" \
    EIDOS_SEMANTIC_MODEL_DIR="/models" \
    PATH="/app/.venv/bin:/opt/eidos/bin:${PATH}"

RUN uv tool install "eidos-ai[semantic]==1.4.0"

EXPOSE 8082
CMD ["python", "-m", "svc_embed", "--host", "0.0.0.0", "--port", "8082"]
