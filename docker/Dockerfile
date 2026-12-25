# Worker sandbox image preloading uv, eidos-ai, and goose (aaif-goose/goose, Apache-2.0).
# Pin GOOSE_VERSION explicitly in production builds; note upstream releases may omit checksum files,
# so audit release artifacts before promoting images to shared clusters.
FROM python:3.14-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates curl tar bzip2 libxcb1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home --shell /bin/bash worker

USER 1000:1000
WORKDIR /workspace

ENV PATH="/home/worker/.local/bin:${PATH}" \
    GOOSE_DISABLE_KEYRING="1"

RUN pip install --no-cache-dir --user uv \
    && uv tool install eidos-ai==1.2.0 \
    && uvx npx-skills add mchawa/eidos --skill '*' --agent universal -g -y \
    && curl -fsSL https://github.com/aaif-goose/goose/releases/download/stable/download_cli.sh \
        | CONFIGURE=false GOOSE_BIN_DIR=/home/worker/.local/bin bash
