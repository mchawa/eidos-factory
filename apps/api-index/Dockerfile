# Stateless HTTP API image for eidos-factory api-index (CNT-API-INDEX, port 8081) and DB migrations.
# Pure Python ASGI control/data plane only (POL-ZERO-LLM-SDKS); zero VCS tooling, indexer CLI, or ML runtimes.
FROM python:3.14-slim-bookworm

ARG UV_VERSION=0.13.13

RUN useradd --uid 1000 --create-home --shell /bin/bash factory

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY packages/factory-core/pyproject.toml packages/factory-core/pyproject.toml
COPY apps/api-index/pyproject.toml apps/api-index/pyproject.toml
COPY apps/svc-embed/pyproject.toml apps/svc-embed/pyproject.toml
COPY apps/worker-indexer/pyproject.toml apps/worker-indexer/pyproject.toml
COPY packages/factory-core/src packages/factory-core/src
COPY apps/api-index/src apps/api-index/src
COPY apps/api-index/alembic apps/api-index/alembic
COPY apps/api-index/scripts apps/api-index/scripts
COPY apps/api-index/openapi.yaml apps/api-index/openapi.yaml

ENV UV_NO_CACHE=1
RUN set -eu; \
    pip install --no-cache-dir "uv==${UV_VERSION}"; \
    uv sync --frozen --no-dev --no-editable --no-cache --package eidos-factory-api-index; \
    chmod +x /app/apps/api-index/scripts/*.sh; \
    chown -R 1000:1000 /app /home/factory

USER 1000:1000
ENV HOME="/home/factory" \
    PATH="/app/.venv/bin:${PATH}"

EXPOSE 8081
CMD ["python", "-m", "api_index", "--host", "0.0.0.0", "--port", "8081"]
