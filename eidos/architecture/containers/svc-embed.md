---
type: tech/container
id: CNT-SVC-EMBED
title: "DB-Free Warm Harrier ONNX Embedding Service"
status: active
container_type: service
runtime: "Python 3.14 / FastAPI / Pydantic v2 / Uvicorn / Eidos CLI (/opt/eidos)"
source_path: "apps/svc-embed/src/svc_embed"
domain: DOM-REMOTE-INDEXING
tier: service

contracts:
  provides:
    - "CTR-SVC-EMBED"
  consumes: []
---
# Container: DB-Free Warm Harrier ONNX Embedding Service

## Architectural Boundary
100% PostgreSQL-free, stateless warm Harrier ONNX embedding pool service (`python -m svc_embed`, default port `8082`, layered across `config/`, `api/`, and `services/` with app-root `openapi.yaml`, `config/.env.example`, and `scripts/.gitkeep`, depending strictly on plain `eidos-factory-core` with ZERO `[db]` extra so `sqlalchemy`, `sqlmodel`, `alembic`, and `psycopg` are never installed, packaged via `apps/svc-embed/Dockerfile` with `"eidos-ai[semantic]==1.4.0"` installed strictly inside isolated `/opt/eidos`) providing `CTR-SVC-EMBED`. Never receives `DATABASE_URL`.

Authenticates `POST /v1/embed` with fail-closed constant-time Bearer checks against `EMBED_INTERNAL_TOKEN` (further isolated via Kubernetes `NetworkPolicy` to ingress strictly from `api-index` and `worker-indexer`), optionally syncs Harrier model weights from RustFS/S3 on startup (`sync_model_cache_from_store`), and manages a bounded pool (`EmbeddingWorkerPool`) of `K` persistent `eidos index embed-worker --model-dir /models` subprocesses with backpressure queuing (`EMBED_MAX_QUEUE_DEPTH`), separate startup vs request timeouts, 4 MiB StreamReader limits, bounded stderr draining, and automatic crash respawn. Exposes `GET /healthz`, `GET /readyz`, and `GET /metrics`.

## Public Surface
- `DEFAULT_EMBED_WORKERS`
- `DEFAULT_MAX_EMBED_BATCH_SIZE`
- `DEFAULT_MAX_EMBED_BODY_BYTES`
- `DEFAULT_MAX_EMBED_TEXT_CHARS`
- `DEFAULT_MAX_QUEUE_DEPTH`
- `DEFAULT_REQUEST_TIMEOUT_SECONDS`
- `DEFAULT_STARTUP_TIMEOUT_SECONDS`
- `INTERNAL_TOKEN_ENV`
- `SERVICE_NAME`
- `EmbeddingPoolError`
- `EmbeddingPoolOverloadedError`
- `EmbeddingWorkerPool`
- `EmbedRequest`
- `EmbedResponse`
- `HealthResponse`
- `ModelSyncResult`
- `ReadyResponse`
- `SvcEmbedSettings`
- `build_svc_embed_app`
- `create_pool_from_env`
- `load_svc_embed_settings`
- `serve_svc_embed`
- `sync_model_cache_from_store`
