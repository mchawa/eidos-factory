---
type: tech/component
id: CMP-EMBED-POOL
title: "Direct Harrier ONNX Worker Pool & Model Cache Sync"
container: CNT-SVC-EMBED
status: active
source_path:
  - "apps/svc-embed/src/svc_embed/config/settings.py"
  - "apps/svc-embed/src/svc_embed/services/harrier.py"
  - "apps/svc-embed/src/svc_embed/services/pool.py"
  - "apps/svc-embed/src/svc_embed/services/model_sync.py"
  - "apps/svc-embed/src/svc_embed/services/model_seed.py"
domain: DOM-REMOTE-INDEXING
---
# Component: Direct Harrier ONNX Worker Pool & Model Cache Sync

## Responsibility
Loads `onnx-community/harrier-oss-v1-0.6b-ONNX` directly via `HarrierEmbeddingEngine` (`onnxruntime`, `tokenizers` 0.x/1.x, `numpy`, dead-GQA KV-cache protobuf pruning, right-padding, `sts_query` prefixing, L2-normalized little-endian `float32` parity with `mchawa/eidos` `EMBEDDING_SCHEMA_VERSION=1`), manages a pool (`EmbeddingWorkerPool`) of `K` persistent `python -m svc_embed.services.harrier --model-dir /models` stdio JSON-lines subprocesses (`shell=False`, allowlisted secret-stripped env, `limit=4 MiB` StreamReader, bounded 4 KiB stderr ring drain) with FIFO bounded pending queue backpressure (`EMBED_MAX_QUEUE_DEPTH` -> `EmbeddingPoolOverloadedError` HTTP `503` + `Retry-After: 1`), separate cold-startup (`EMBED_STARTUP_TIMEOUT_SECONDS`) vs request (`EMBED_REQUEST_TIMEOUT_SECONDS` -> `504` + kill/respawn) timeouts, single-retry automatic crash recovery, idempotent one-shot Harrier ONNX model seeding (`seed_model_to_store`, `python -m svc_embed.services.model_seed`, using redirect-safe SHA-256-verified `download_harrier_artifacts` over `httpx`, bounded `EMBED_SEED_STORAGE_WAIT_SECONDS` storage readiness retries, variant ONNX guards, payload-first `model-manifest.json`-last upload, and post-publish remote orphan pruning), and atomic all-or-nothing SHA-256 manifest-verified startup model-cache sync from RustFS/S3 (`sync_model_cache_from_store`, enforcing variant parity, pruning stale local files, separating hard `integrity_error` from retryable `awaiting_seed` under `HF_HUB_OFFLINE=1`).

## Public Surface
- `SvcEmbedSettings`
- `load_svc_embed_settings`
- `HARRIER_ARTIFACT_MANIFEST`
- `HARRIER_EMBEDDING_DIM`
- `HARRIER_HF_REVISION`
- `HARRIER_MODEL_ID`
- `HarrierArtifactError`
- `HarrierEmbeddingEngine`
- `download_harrier_artifacts`
- `format_harrier_query`
- `EmbeddingWorkerPool`
- `EmbeddingPoolError`
- `EmbeddingPoolOverloadedError`
- `create_pool_from_env`
- `MODEL_MANIFEST_FILENAME`
- `MODEL_MANIFEST_SCHEMA_VERSION`
- `ModelIntegrityError`
- `ModelManifest`
- `ModelManifestFile`
- `ModelSeedError`
- `ModelSeedResult`
- `ModelSyncResult`
- `seed_model_to_store`
- `sync_model_cache_from_store`
- `DEFAULT_EMBED_WORKERS`
- `DEFAULT_MAX_EMBED_BATCH_SIZE`
- `DEFAULT_MAX_EMBED_TEXT_CHARS`
- `DEFAULT_MAX_QUEUE_DEPTH`
- `DEFAULT_STARTUP_TIMEOUT_SECONDS`
- `DEFAULT_REQUEST_TIMEOUT_SECONDS`
