# Starter sandbox worker image layered with Eidos CLI.
# In Phase 1+, install your chosen ACP/CLI harness (goose, opencode, codex, gemini)
# and project-specific toolchains in a derived image.
FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash worker

USER worker
WORKDIR /workspace

ENV PATH="/home/worker/.local/bin:${PATH}"
RUN pip install --no-cache-dir --user uv \
    && uv tool install eidos-ai
