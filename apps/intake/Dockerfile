# Control-plane image for eidos-factory intake HTTP server (CNT-FACTORY-INTAKE, port 8080) and db-upgrade/register-repo.
# Contains zero LLM SDKs (POL-ZERO-LLM-SDKS) and zero coding-agent harness binaries.
# eidos-ai is installed under /opt/eidos so mounting writable emptyDir/tmpfs at /home/factory never shadows it.
FROM python:3.14-slim-bookworm

ARG UV_VERSION=0.13.13

RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home --shell /bin/bash factory \
    && mkdir -p /opt/eidos/bin /opt/eidos/uv-tools

WORKDIR /app
COPY pyproject.toml uv.lock README.md alembic.ini ./
COPY packages/factory-core/pyproject.toml packages/factory-core/pyproject.toml
COPY apps/intake/pyproject.toml apps/intake/pyproject.toml
COPY apps/index-service/pyproject.toml apps/index-service/pyproject.toml
COPY apps/console-api/pyproject.toml apps/console-api/pyproject.toml
COPY apps/worker/pyproject.toml apps/worker/pyproject.toml
COPY packages/factory-core/src packages/factory-core/src
COPY apps/index-service/src apps/index-service/src
COPY apps/worker/src apps/worker/src
COPY apps/intake/src apps/intake/src

ENV UV_NO_CACHE=1
RUN set -eu; \
    pip install --no-cache-dir "uv==${UV_VERSION}"; \
    uv sync --frozen --no-dev --no-editable --no-cache --package eidos-factory-intake; \
    chown -R 1000:1000 /app /home/factory /opt/eidos

USER 1000:1000
ENV HOME="/home/factory" \
    UV_TOOL_DIR="/opt/eidos/uv-tools" \
    UV_TOOL_BIN_DIR="/opt/eidos/bin" \
    PATH="/app/.venv/bin:/opt/eidos/bin:${PATH}"

RUN uv tool install eidos-ai==1.2.0

EXPOSE 8080
CMD ["eidos-factory", "serve-intake", "--host", "0.0.0.0", "--port", "8080"]
