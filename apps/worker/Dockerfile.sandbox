# Worker sandbox image preloading pinned uv, eidos-ai, local Eidos skills, and checksum-verified goose (Apache-2.0).
# Tools and skills live under /opt/eidos so mounting writable emptyDir at /home/worker never shadows them.
FROM python:3.14-slim-bookworm

ARG TARGETARCH
ARG UV_VERSION=0.13.13
ARG GOOSE_VERSION=v1.64.0
ARG GOOSE_SHA256_AMD64=60d18abe7a93a38b4986192e317e11346761c4d25a5bd6faf831a1fc3246f4ad
ARG GOOSE_SHA256_ARM64=0249f932e4018d6989e6ab5333c4fbfc6c886e1e2fffe9f250610008737da0f2

RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates curl tar bzip2 libxcb1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home --shell /bin/bash worker \
    && mkdir -p /workspace /home/worker /opt/eidos/bin /opt/eidos/uv-tools /opt/eidos/python-user /opt/eidos/skills \
    && chown -R 1000:1000 /workspace /home/worker /opt/eidos

COPY --chown=1000:1000 .agents/skills /opt/eidos/skills

USER 1000:1000
WORKDIR /workspace

ENV HOME="/home/worker" \
    PYTHONUSERBASE="/opt/eidos/python-user" \
    UV_TOOL_DIR="/opt/eidos/uv-tools" \
    UV_TOOL_BIN_DIR="/opt/eidos/bin" \
    EIDOS_SKILLS_DIR="/opt/eidos/skills" \
    PATH="/opt/eidos/bin:/opt/eidos/python-user/bin:${PATH}" \
    GOOSE_DISABLE_KEYRING="1"

RUN set -eu; \
    pip install --no-cache-dir --user "uv==${UV_VERSION}"; \
    uv tool install eidos-ai==1.2.0; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "${arch}" in \
        amd64) triple="x86_64-unknown-linux-gnu"; expected_sha="${GOOSE_SHA256_AMD64}" ;; \
        arm64) triple="aarch64-unknown-linux-gnu"; expected_sha="${GOOSE_SHA256_ARM64}" ;; \
        *) echo "Unsupported TARGETARCH: ${arch}" >&2; exit 1 ;; \
    esac; \
    tarball="goose-${triple}.tar.bz2"; \
    url="https://github.com/aaif-goose/goose/releases/download/${GOOSE_VERSION}/${tarball}"; \
    curl -fsSL "${url}" -o "/tmp/${tarball}"; \
    printf '%s  %s\n' "${expected_sha}" "/tmp/${tarball}" | sha256sum -c -; \
    tar -xjf "/tmp/${tarball}" -C /opt/eidos/bin goose; \
    chmod 0755 /opt/eidos/bin/goose; \
    rm -f "/tmp/${tarball}"
