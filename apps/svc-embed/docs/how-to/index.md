# `svc-embed` How-to guides

## Run locally (Harrier ONNX default)

Start from the canonical environment template at `apps/svc-embed/config/.env.example`, configure an internal Bearer token, and launch the service on port `8082`:

```bash
export EMBED_INTERNAL_TOKEN="replace-with-internal-service-token"
export EMBED_BACKEND="harrier"
export EMBED_ENABLED="true"
export EMBED_WORKERS="2"
export EIDOS_SEMANTIC_MODEL_DIR="/models"

uv run python -m svc_embed --host 127.0.0.1 --port 8082
```

To run in degraded/disabled mode (readiness probe `200`, `POST /v1/embed` returns `503`):

```bash
export EMBED_ENABLED="false"
uv run python -m svc_embed --host 127.0.0.1 --port 8082
```

## Use an OpenAI-compatible embedding backend (`EMBED_BACKEND=openai_compat`)

Switch `svc-embed` to any OpenAI-compatible `/v1/embeddings` endpoint without installing LLM SDKs or downloading local ONNX weights. In `openai_compat` mode, RustFS/S3 `model-seed` and `/models` startup cache syncing are **skipped completely**.

!!! note "Vector dimension compatibility with `mchawa/eidos`"
    `svc-embed` accepts any positive vector dimension (`embedding_dim >= 1`). Because `mchawa/eidos` (`EMBEDDING_SCHEMA_VERSION=1`) currently validates `1024`-dimensional float32 vectors, pass `EMBED_UPSTREAM_DIMENSIONS=1024` for Matryoshka models (such as `text-embedding-3-small`, `text-embedding-3-large`, or `gemini-embedding-001`) or select a `1024`-dim model (such as `bge-m3` / `mxbai-embed-large`) when serving `eidos` clients.

### OpenAI

```bash
export EMBED_INTERNAL_TOKEN="replace-with-internal-service-token"
export EMBED_BACKEND="openai_compat"
export EMBED_UPSTREAM_URL="https://api.openai.com/v1/embeddings"
export EMBED_UPSTREAM_MODEL="text-embedding-3-small"
export EMBED_UPSTREAM_API_KEY="replace-with-openai-api-key"
export EMBED_UPSTREAM_DIMENSIONS="1024"
export EMBED_UPSTREAM_ENCODING_FORMAT="base64" # or "float" (default)
export EMBED_UPSTREAM_MAX_CONCURRENCY="4"

uv run python -m svc_embed --host 127.0.0.1 --port 8082
```

### Azure OpenAI

Azure OpenAI requires a query string (`?api-version=...`) and a raw `api-key` header (non-`Authorization` header names send the key verbatim without `Bearer `):

```bash
export EMBED_INTERNAL_TOKEN="replace-with-internal-service-token"
export EMBED_BACKEND="openai_compat"
export EMBED_UPSTREAM_URL="https://<resource>.openai.azure.com/openai/deployments/<deployment>/embeddings?api-version=2024-02-01"
export EMBED_UPSTREAM_MODEL="<deployment>"
export EMBED_UPSTREAM_API_KEY="replace-with-azure-api-key"
export EMBED_UPSTREAM_API_KEY_HEADER="api-key"
export EMBED_UPSTREAM_DIMENSIONS="1024"

uv run python -m svc_embed --host 127.0.0.1 --port 8082
```

### Google Gemini (OpenAI-compatible endpoint)

```bash
export EMBED_INTERNAL_TOKEN="replace-with-internal-service-token"
export EMBED_BACKEND="openai_compat"
export EMBED_UPSTREAM_URL="https://generativelanguage.googleapis.com/v1beta/openai/embeddings"
export EMBED_UPSTREAM_MODEL="gemini-embedding-001"
export EMBED_UPSTREAM_API_KEY="replace-with-gemini-api-key"
export EMBED_UPSTREAM_DIMENSIONS="1024"

uv run python -m svc_embed --host 127.0.0.1 --port 8082
```

### Self-hosted Ollama, vLLM, or Hugging Face TEI

Leave `EMBED_UPSTREAM_API_KEY` empty for unauthenticated local/cluster runtimes, set `EMBED_UPSTREAM_ENCODING_FORMAT="none"` if a proxy rejects `encoding_format`, and use `EMBED_QUERY_PREFIX` / `EMBED_DOC_PREFIX` for asymmetric models (trailing spaces are preserved verbatim):

```bash
export EMBED_INTERNAL_TOKEN="replace-with-internal-service-token"
export EMBED_BACKEND="openai_compat"
# Ollama: http://127.0.0.1:11434/v1/embeddings
# vLLM:   http://127.0.0.1:8000/v1/embeddings
# TEI:    http://127.0.0.1:8080/v1/embeddings
export EMBED_UPSTREAM_URL="http://127.0.0.1:11434/v1/embeddings"
export EMBED_UPSTREAM_MODEL="bge-m3"
export EMBED_UPSTREAM_API_KEY=""
export EMBED_UPSTREAM_ENCODING_FORMAT="none"
export EMBED_QUERY_PREFIX="query: "
export EMBED_DOC_PREFIX="passage: "

uv run python -m svc_embed --host 127.0.0.1 --port 8082
```

## Seed and sync Harrier ONNX model artifacts from RustFS/S3

Applies only when `EMBED_BACKEND=harrier` (skipped completely in `openai_compat` mode). Seed pinned Harrier ONNX weights once into RustFS/S3 (uploads payload files first, writes `model-manifest.json` last, safe to re-run idempotently):

```bash
export STORAGE_BACKEND="s3"
export S3_ENDPOINT_URL="http://rustfs:9000"
export S3_BUCKET="eidos-snapshots"
export S3_REGION="us-east-1"
export S3_ACCESS_KEY_ID="rustfsadmin"
export S3_SECRET_ACCESS_KEY="replace-with-storage-secret"
export S3_FORCE_PATH_STYLE="true"
export EMBED_MODEL_S3_PREFIX="models/harrier-oss-v1-0.6b/quantized"
export EIDOS_SEMANTIC_MODEL_DIR="/models"
export HF_HUB_OFFLINE="1"

# Download pinned Harrier ONNX artifacts directly over HTTPS and publish to RustFS/S3
python -m svc_embed.services.model_seed

# Or import from a pre-staged local directory in air-gapped networks
python -m svc_embed.services.model_seed --local-dir /path/to/harrier-model
```

With `HF_HUB_OFFLINE=1`, `svc-embed` requires `model-manifest.json` under `EMBED_MODEL_S3_PREFIX`, fails closed (`integrity_error=True`, `/readyz` and `/v1/embed` `503`) if storage env vars are missing or invalid, checks `EIDOS_SEMANTIC_VARIANT` parity, stages and verifies every artifact's path safety, size, and SHA-256 digest before atomically committing files and pruning stale local artifacts. Corrupted manifests or mismatched digests fail closed permanently (`/readyz` and `/v1/embed` return `503` without warming workers or tearing existing `/models` caches); missing manifests or transient pre-manifest RustFS outages stay fail-closed (`503`) while retrying with bounded exponential backoff + jitter (starting at `EMBED_MODEL_SYNC_RETRY_SECONDS`, default `5s`, capped at `60s`) until `model-seed` finishes and workers warm automatically. When `EMBED_ENABLED=false` or `EMBED_BACKEND=openai_compat`, model sync is skipped completely.

## Encode texts via `/v1/embed`

```bash
curl -sS -X POST http://127.0.0.1:8082/v1/embed \
  -H "Authorization: Bearer ${EMBED_INTERNAL_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"texts": ["authentication token verification"], "is_query": true}'
```

Inspect liveness, readiness, and Prometheus telemetry:

```bash
curl -sS http://127.0.0.1:8082/healthz
curl -sS http://127.0.0.1:8082/readyz
curl -sS http://127.0.0.1:8082/metrics
```

## Run the test suite

```bash
uv run pytest apps/svc-embed/tests --cov=apps/svc-embed/src/svc_embed --cov-report=term-missing
```
