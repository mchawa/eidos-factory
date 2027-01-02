---
type: tech/container
id: CNT-SVC-EMBED
title: "DB-Free Warm Harrier ONNX Embedding Service"
status: active
container_type: service
runtime: "Python 3.14 / FastAPI / Pydantic v2 / Uvicorn / ONNX Runtime"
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
100% PostgreSQL-free, stateless warm Harrier ONNX embedding pool service (`python -m svc_embed`, default port `8082`, layered across `config/`, `api/`, and `services/` with app-root `openapi.yaml`, `config/.env.example`, and `scripts/.gitkeep`, depending strictly on plain `eidos-factory-core` with ZERO `[db]` extra so `sqlalchemy`, `sqlmodel`, `alembic`, and `psycopg` are never installed, running `onnxruntime`, `tokenizers`, and `numpy` directly in `apps/svc-embed`'s virtualenv with zero `eidos-ai` CLI dependency) providing `CTR-SVC-EMBED`. Never receives `DATABASE_URL`.

Authenticates `POST /v1/embed` with fail-closed constant-time Bearer checks against `EMBED_INTERNAL_TOKEN` (further isolated via Kubernetes `NetworkPolicy` to ingress strictly from `api-index` and `worker-indexer`, with egress strictly limited to DNS and bundled RustFS `:9000` in base manifests so pods run air-gapped under `HF_HUB_OFFLINE=1`), ships an idempotent one-shot model seeding entrypoint (`python -m svc_embed.services.model_seed`, `seed_model_to_store`) downloading pinned Harrier artifacts directly via `download_harrier_artifacts` over `httpx` and publishing payload artifacts before `model-manifest.json`, verifies downloaded weights against `model-manifest.json` SHA-256 checksums on startup (`sync_model_cache_from_store`, failing closed on corruption or missing manifests when `HF_HUB_OFFLINE=1`), and manages a bounded pool (`EmbeddingWorkerPool`) of `K` persistent `python -m svc_embed.services.harrier --model-dir /models` subprocesses (`HarrierEmbeddingEngine`) with backpressure queuing (`EMBED_MAX_QUEUE_DEPTH`), separate startup vs request timeouts, 4 MiB StreamReader limits, bounded stderr draining, and automatic crash respawn. Exposes `GET /healthz`, `GET /readyz`, and `GET /metrics` (including `svc_embed_model_sync_status`: `1` synced/disabled, `0` awaiting seed or transient retry, `-1` integrity error).

## Public Surface
- `DEFAULT_EMBED_WORKERS`
- `DEFAULT_MAX_EMBED_BATCH_SIZE`
- `DEFAULT_MAX_EMBED_BODY_BYTES`
- `DEFAULT_MAX_EMBED_TEXT_CHARS`
- `DEFAULT_MAX_QUEUE_DEPTH`
- `DEFAULT_REQUEST_TIMEOUT_SECONDS`
- `DEFAULT_STARTUP_TIMEOUT_SECONDS`
- `HARRIER_ARTIFACT_MANIFEST`
- `HARRIER_EMBEDDING_DIM`
- `HARRIER_HF_REVISION`
- `HARRIER_MODEL_ID`
- `INTERNAL_TOKEN_ENV`
- `MODEL_MANIFEST_FILENAME`
- `MODEL_MANIFEST_SCHEMA_VERSION`
- `SERVICE_NAME`
- `EmbeddingPoolError`
- `EmbeddingPoolOverloadedError`
- `EmbeddingWorkerPool`
- `EmbedRequest`
- `EmbedResponse`
- `HarrierArtifactError`
- `HarrierEmbeddingEngine`
- `HealthResponse`
- `ModelIntegrityError`
- `ModelManifest`
- `ModelManifestFile`
- `ModelSeedError`
- `ModelSeedResult`
- `ModelSyncResult`
- `ReadyResponse`
- `SvcEmbedSettings`
- `build_svc_embed_app`
- `create_pool_from_env`
- `download_harrier_artifacts`
- `format_harrier_query`
- `load_svc_embed_settings`
- `seed_model_to_store`
- `serve_svc_embed`
- `sync_model_cache_from_store`
