# `svc-embed` How-to guides

## Run locally

Start from the canonical environment template at `apps/svc-embed/config/.env.example`, configure an internal Bearer token, and launch the service on port `8082`:

```bash
export EMBED_INTERNAL_TOKEN="replace-with-internal-service-token"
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

## Sync Harrier ONNX model artifacts from RustFS/S3 on startup

When running stateless pods without a shared persistent volume, set `EMBED_MODEL_S3_PREFIX` together with S3/RustFS credentials:

```bash
export STORAGE_BACKEND="s3"
export S3_ENDPOINT_URL="http://rustfs:9000"
export S3_BUCKET="eidos-snapshots"
export S3_REGION="us-east-1"
export S3_ACCESS_KEY_ID="rustfsadmin"
export S3_SECRET_ACCESS_KEY="replace-with-storage-secret"
export S3_FORCE_PATH_STYLE="true"
export EMBED_MODEL_S3_PREFIX="models/harrier-oss-v1-270m/"
export EIDOS_SEMANTIC_MODEL_DIR="/models"
```

Startup sync fails open with a warning if object storage is temporarily unreachable so pre-mounted `/models` caches remain usable.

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
