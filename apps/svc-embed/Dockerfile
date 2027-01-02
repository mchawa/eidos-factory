# Stateless DB-free warm Harrier ONNX embedding pool image (CNT-SVC-EMBED, port 8082).
# Runs onnxruntime, tokenizers, and numpy directly in apps/svc-embed's venv with zero eidos-ai CLI wrapper,
# zero LLM SDKs (POL-ZERO-LLM-SDKS), and zero git/PostgreSQL dependencies.
FROM python:3.14-slim-bookworm

ARG UV_VERSION=0.13.13

RUN useradd --uid 1000 --create-home --shell /bin/bash factory \
    && mkdir -p /models /staging

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY packages/factory-core/pyproject.toml packages/factory-core/pyproject.toml
COPY apps/api-index/pyproject.toml apps/api-index/pyproject.toml
COPY apps/svc-embed/pyproject.toml apps/svc-embed/pyproject.toml
COPY apps/worker-indexer/pyproject.toml apps/worker-indexer/pyproject.toml

ENV UV_NO_CACHE=1
RUN set -eu; \
    pip install --no-cache-dir "uv==${UV_VERSION}"; \
    uv sync --locked --no-dev --no-editable --no-cache --no-install-workspace --package eidos-factory-svc-embed

COPY packages/factory-core/src packages/factory-core/src
COPY apps/svc-embed/src apps/svc-embed/src
COPY apps/svc-embed/openapi.yaml apps/svc-embed/openapi.yaml

RUN set -eu; \
    uv sync --locked --no-dev --no-editable --no-cache --package eidos-factory-svc-embed; \
    chown -R root:root /app; \
    chmod -R a+rX,go-w /app; \
    chown -R 1000:1000 /home/factory /models /staging

USER 1000:1000
ENV HOME="/home/factory" \
    EIDOS_SEMANTIC_MODEL_DIR="/models" \
    PATH="/app/.venv/bin:${PATH}"

EXPOSE 8082
CMD ["python", "-m", "svc_embed", "--host", "0.0.0.0", "--port", "8082"]
