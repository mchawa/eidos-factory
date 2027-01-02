---
type: tech/component
id: CMP-EMBED-POOL
title: "Embedding Backends, Harrier ONNX Pool & Model Cache Sync"
container: CNT-SVC-EMBED
status: active
source_path:
  - "apps/svc-embed/src/svc_embed/config/settings.py"
  - "apps/svc-embed/src/svc_embed/services/harrier.py"
  - "apps/svc-embed/src/svc_embed/services/openai_compat.py"
  - "apps/svc-embed/src/svc_embed/services/pool.py"
  - "apps/svc-embed/src/svc_embed/services/model_sync.py"
  - "apps/svc-embed/src/svc_embed/services/model_seed.py"
domain: DOM-REMOTE-INDEXING
---
# Component: Embedding Backends, Harrier ONNX Pool & Model Cache Sync

## Responsibility
Owns `svc-embed` runtime configuration (`SvcEmbedSettings`, `load_svc_embed_settings`, `EMBED_BACKEND=harrier|openai_compat`, `EMBED_ONNX_INTRA_OP_THREADS`, `EMBED_MODEL_SYNC_RETRY_SECONDS`, `EMBED_SEED_STORAGE_WAIT_SECONDS`) and both interchangeable embedding execution backends plus Harrier model-cache lifecycle:
- **Local Harrier ONNX Pool (`harrier.py`, `pool.py`, `model_sync.py`, `model_seed.py`)**: Loads `onnx-community/harrier-oss-v1-0.6b-ONNX` directly via `HarrierEmbeddingEngine` (`onnxruntime`, `tokenizers` 0.x/1.x, `numpy`, dead-GQA KV-cache protobuf pruning, cgroup v2/v1 CPU quota-aware `detect_available_cpus` / `resolve_onnx_intra_op_threads` sizing with `inter_op_num_threads=1`, defensive empty-token `[HARRIER_PAD_TOKEN_ID]` guard, right-padding, `sts_query` prefixing, explicit little-endian `<f4` L2-normalized `float32` parity with `mchawa/eidos` `EMBEDDING_SCHEMA_VERSION=1`), manages a pool (`EmbeddingWorkerPool`, with `aclose()`/`stop()`) of `K` persistent `python -m svc_embed.services.harrier --model-dir /models` stdio JSON-lines subprocesses (`shell=False`, allowlisted secret-stripped env injecting `EMBED_ONNX_INTRA_OP_THREADS`, `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, and `TOKENIZERS_PARALLELISM="false"`, `limit=4 MiB` StreamReader, bounded 4 KiB stderr ring drain) with FIFO bounded pending queue backpressure (`EMBED_MAX_QUEUE_DEPTH` -> `EmbeddingPoolOverloadedError` HTTP `503` + `Retry-After: 1`), a single end-to-end `EMBED_REQUEST_TIMEOUT_SECONDS` deadline covering queue wait + startup + RPC (`504` + kill/respawn), automatic crash and dead-on-boot slot recovery via `trigger_recovery()` with bounded exponential backoff, idempotent one-shot Harrier ONNX model seeding (`seed_model_to_store`, `python -m svc_embed.services.model_seed`, using redirect-safe SHA-256-verified `download_harrier_artifacts` rejecting non-positive `timeout_seconds` over `httpx`, bounded `EMBED_SEED_STORAGE_WAIT_SECONDS` storage readiness retries, `VARIANT_FILES` ONNX checks including `fp32` `onnx/model.onnx_data_1`, payload-first `model-manifest.json`-last upload, and post-publish remote orphan pruning), and atomic all-or-nothing SHA-256 manifest-verified startup model-cache sync from RustFS/S3 (`sync_model_cache_from_store`, enforcing variant parity, pruning stale local files, failing closed on missing/invalid storage env or model dir under `HF_HUB_OFFLINE=1` when `EMBED_MODEL_S3_PREFIX` is configured, and separating hard `integrity_error` from retryable `awaiting_seed`).
- **Model-Agnostic OpenAI-Compatible HTTP Backend (`openai_compat.py`)**: Implements `OpenAICompatEmbedBackend` (`create_openai_compat_backend_from_env`) strictly over `httpx`, `orjson`, and Python stdlib (zero LLM SDKs, zero `numpy`/ONNX dependencies) sharing the runtime pool contract (`start`, `aclose`/`stop`, `embed`, `status`, `is_ready`, `workers_ready`/`workers_total`, `queue_depth`, `model_id`, `embedding_dim`, `backend="openai_compat"`). Validates `EMBED_UPSTREAM_URL` (blocking non-HTTP(S), control chars, whitespace, `#` fragments, backslashes, and embedded `user:pass@` credentials while permitting Azure `?api-version=...` query strings), printable ASCII `EMBED_UPSTREAM_API_KEY` (`repr=False`) and HTTP header tokens (`EMBED_UPSTREAM_API_KEY_HEADER`, formatting `Authorization` as `Bearer <key>` and custom headers like `api-key` as raw `<key>`), enforces `follow_redirects=False` on both client and request plus a bounded `16 MiB` streaming response cap (`DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES`), enforces bounded `EMBED_UPSTREAM_MAX_CONCURRENCY` + FIFO `EMBED_MAX_QUEUE_DEPTH` backpressure (`503` + `Retry-After`) and upstream `429`/`503` overload mapping, preserves raw `EMBED_QUERY_PREFIX`/`EMBED_DOC_PREFIX` whitespace, decodes both float-list (rejecting `bool`) and base64 float32 responses sorted by unique `0..N-1` indices with finiteness/dimension checks, L2-normalizes and packs little-endian float32 base64 vectors, latches `embedding_dim` while keeping `model_id` stable (`upstream_model`), and redacts API keys from `repr`, logs, and errors.

## Public Surface
- `SvcEmbedSettings`
- `load_svc_embed_settings`
- `EmbedBackendType`
- `UpstreamEncodingFormat`
- `DEFAULT_EMBED_BACKEND`
- `DEFAULT_MODEL_SYNC_RETRY_MAX_SECONDS`
- `DEFAULT_SEED_STORAGE_WAIT_SECONDS`
- `DEFAULT_UPSTREAM_API_KEY_HEADER`
- `DEFAULT_UPSTREAM_ENCODING_FORMAT`
- `DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES`
- `HARRIER_ARTIFACT_MANIFEST`
- `HARRIER_EMBEDDING_DIM`
- `HARRIER_HF_REVISION`
- `HARRIER_MODEL_ID`
- `HarrierArtifactError`
- `HarrierEmbeddingEngine`
- `detect_available_cpus`
- `resolve_onnx_intra_op_threads`
- `download_harrier_artifacts`
- `format_harrier_query`
- `EmbedBatchResult`
- `OpenAICompatEmbedBackend`
- `create_openai_compat_backend_from_env`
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
