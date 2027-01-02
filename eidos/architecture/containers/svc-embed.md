---
type: tech/container
id: CNT-SVC-EMBED
title: "DB-Free Warm Embedding Service (Harrier ONNX & OpenAI-Compatible)"
status: active
container_type: service
runtime: "Python 3.14 / FastAPI / Pydantic v2 / Uvicorn / httpx / ONNX Runtime"
source_path: "apps/svc-embed/src/svc_embed"
domain: DOM-REMOTE-INDEXING
tier: service

contracts:
  provides:
    - "CTR-SVC-EMBED"
  consumes: []

decisions:
  - id: DEC-SVC-EMBED-OPENAI-COMPAT-BACKEND
    title: "Support Model-Agnostic OpenAI-Compatible HTTP Embeddings Directly Over httpx Inside CMP-EMBED-POOL"
    decision: "Extend svc-embed with an opt-in EMBED_BACKEND=openai_compat mode (OpenAICompatEmbedBackend in apps/svc-embed/src/svc_embed/services/openai_compat.py under CMP-EMBED-POOL, keeping EMBED_BACKEND=harrier as the default) built strictly on httpx, orjson, and Python stdlib (zero LLM SDKs, zero numpy/ONNX imports in openai_compat.py). Skip RustFS/S3 model cache sync in openai_compat mode, validate EMBED_UPSTREAM_URL and printable ASCII API keys/header tokens, enforce follow_redirects=False and a 16 MiB streaming response cap, preserve raw EMBED_QUERY_PREFIX/EMBED_DOC_PREFIX whitespace, decode float-list and base64 float32 payloads sorted by unique 0..N-1 indices with finiteness/dimension validation and L2 normalization, keep model_id stable as EMBED_UPSTREAM_MODEL across /readyz and POST /v1/embed, and report additive ReadyResponse.backend."
    rationale: "Allows operators to plug in OpenAI, Azure OpenAI, Gemini OpenAI-compat, Ollama, vLLM, or Hugging Face TEI without changing api-index, worker-indexer, or Eidos CLI contracts, while honoring POL-ZERO-LLM-SDKS, preventing API key leakage across redirects or logs, and avoiding single-file C4 component bloat."
    rejected_alternatives:
      - option: "Add the official openai Python SDK or litellm to apps/svc-embed"
        reason_rejected: "Violates POL-ZERO-LLM-SDKS, pulls heavy transitive dependencies, and weakens control over redirect handling, bounded streaming reads, and secret redaction."
      - option: "Run OpenAI-compatible HTTP calls inside persistent stdio worker subprocesses"
        reason_rejected: "Adds unnecessary process and IPC overhead when bounded asyncio concurrency slots plus httpx.AsyncClient already deliver FIFO backpressure and cancellation without native ONNX crash risk."
      - option: "Create a standalone single-file CMP-EMBED-OPENAI-COMPAT component spec"
        reason_rejected: "Splits SvcEmbedSettings, EmbeddingPoolError, and backend lifecycle factories unnecessarily across two components when CMP-EMBED-POOL already owns svc-embed configuration and execution backends."
    graduated_from: DLT-2027-004-ADD-OPENAI-C2B4
  - id: DEC-SVC-EMBED-ASYNC-STARTUP-AND-CGROUP-THREADS
    title: "Decouple Harrier Startup Warmup From ASGI Lifespan Binding and Cap ONNX Threads to Container cgroup Quota"
    decision: "Run Harrier initial model-cache sync and EmbeddingWorkerPool.start() inside a supervised background asyncio.Task during FastAPI lifespan so Uvicorn binds :8082 and /healthz returns 200 immediately while /readyz and /v1/embed stay fail-closed 503 until warmup completes; size ONNX intra_op_num_threads from cgroup v2/v1 CPU quota divided by EMBED_WORKERS (with inter_op_num_threads=1 and explicit OMP/OPENBLAS/MKL/TOKENIZERS_PARALLELISM env caps); and enforce a single end-to-end request_timeout_seconds deadline with automatic dead-on-boot slot recovery."
    rationale: "Prevents Kubernetes livenessProbe SIGKILL loops during multi-minute Harrier model download/ONNX warmup without weakening readiness gates, eliminates CPU thread oversubscription across multi-worker containers, and bounds tail request latency against upstream 35s proxy timeouts."
    rejected_alternatives:
      - option: "Keep synchronous lifespan blocking and rely solely on Kubernetes startupProbe overrides"
        reason_rejected: "Leaves Compose/non-K8s liveness probes and default manifests vulnerable to startup kills whenever cold ONNX downloads exceed probe windows."
      - option: "Let onnxruntime and OpenBLAS default to host os.cpu_count() threads per worker subprocess"
        reason_rejected: "Causes severe CPU throttling and thread contention on container nodes with low cgroup CPU quotas."
    graduated_from: DLT-2027-006-HARDEN-SECURITY-DAD1
---
# Container: DB-Free Warm Embedding Service (Harrier ONNX & OpenAI-Compatible)

## Architectural Boundary
100% PostgreSQL-free, stateless embedding service (`python -m svc_embed`, default port `8082`, layered across `config/`, `api/`, and `services/` with app-root `openapi.yaml`, `config/.env.example`, and `scripts/.gitkeep`, depending strictly on plain `eidos-factory-core` with ZERO `[db]` extra so `sqlalchemy`, `sqlmodel`, `alembic`, and `psycopg` are never installed, and zero LLM SDKs under `POL-ZERO-LLM-SDKS`) providing `CTR-SVC-EMBED`. Never receives `DATABASE_URL`.

Authenticates `POST /v1/embed` with fail-closed constant-time Bearer checks against `EMBED_INTERNAL_TOKEN` (further isolated via Kubernetes `NetworkPolicy` to ingress strictly from `api-index`, `worker-indexer`, and `monitoring` namespace metrics scrapers, with egress strictly limited to DNS and bundled RustFS `:9000` in base manifests for air-gapped Harrier mode, or extended via a deployment egress override when `EMBED_BACKEND=openai_compat` reaches an external HTTPS provider). Supports two selectable runtime backends via `EMBED_BACKEND`:
- **`harrier` (default)**: Runs `onnxruntime`, `tokenizers`, and `numpy` directly in `apps/svc-embed`'s virtualenv (zero `eidos-ai` CLI dependency), ships an idempotent one-shot model seeding entrypoint (`python -m svc_embed.services.model_seed`, `seed_model_to_store`) downloading pinned Harrier artifacts directly via `download_harrier_artifacts` over `httpx` and publishing payload artifacts before `model-manifest.json`, verifies downloaded weights against `model-manifest.json` SHA-256 checksums on startup inside a non-blocking supervised background task (`sync_model_cache_from_store`, failing closed on corruption, missing manifests, or missing/invalid storage env when `HF_HUB_OFFLINE=1` with bounded exponential backoff + jitter retries), and manages a bounded pool (`EmbeddingWorkerPool`) of `K` persistent `python -m svc_embed.services.harrier --model-dir /models` subprocesses (`HarrierEmbeddingEngine` with cgroup-aware thread caps and `inter_op_num_threads=1`) with backpressure queuing (`EMBED_MAX_QUEUE_DEPTH`), single end-to-end request deadlines, 4 MiB StreamReader limits, bounded stderr draining, and automatic crash / dead-on-boot slot respawn.
- **`openai_compat` (optional)**: Skips S3/RustFS `sync_model_cache_from_store` and `/models` completely and delegates encoding to `OpenAICompatEmbedBackend` over `httpx` + `orjson` + stdlib (`follow_redirects=False`, bounded 16 MiB response cap, bounded `EMBED_UPSTREAM_MAX_CONCURRENCY` + FIFO `EMBED_MAX_QUEUE_DEPTH` backpressure, raw `EMBED_QUERY_PREFIX`/`EMBED_DOC_PREFIX`, float-list & base64 float32 decoding with index sorting, finiteness/dimension checks, L2 normalization, and strict API key redaction).

Exposes `GET /healthz`, `GET /readyz` (with additive `backend`), and `GET /metrics` (including `svc_embed_model_sync_status`: `1` synced/disabled/`openai_compat` skipped, `0` awaiting seed or transient retry, `-1` integrity error).

## Public Surface
- `DEFAULT_EMBED_BACKEND`
- `DEFAULT_EMBED_WORKERS`
- `DEFAULT_MAX_EMBED_BATCH_SIZE`
- `DEFAULT_MAX_EMBED_BODY_BYTES`
- `DEFAULT_MAX_EMBED_TEXT_CHARS`
- `DEFAULT_MAX_QUEUE_DEPTH`
- `DEFAULT_REQUEST_TIMEOUT_SECONDS`
- `DEFAULT_STARTUP_TIMEOUT_SECONDS`
- `DEFAULT_UPSTREAM_API_KEY_HEADER`
- `DEFAULT_UPSTREAM_ENCODING_FORMAT`
- `DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES`
- `HARRIER_ARTIFACT_MANIFEST`
- `HARRIER_EMBEDDING_DIM`
- `HARRIER_HF_REVISION`
- `HARRIER_MODEL_ID`
- `INTERNAL_TOKEN_ENV`
- `MODEL_MANIFEST_FILENAME`
- `MODEL_MANIFEST_SCHEMA_VERSION`
- `SERVICE_NAME`
- `EmbedBackendType`
- `EmbedBatchResult`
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
- `OpenAICompatEmbedBackend`
- `ReadyResponse`
- `SvcEmbedSettings`
- `UpstreamEncodingFormat`
- `build_svc_embed_app`
- `create_openai_compat_backend_from_env`
- `create_pool_from_env`
- `download_harrier_artifacts`
- `format_harrier_query`
- `load_svc_embed_settings`
- `seed_model_to_store`
- `serve_svc_embed`
- `sync_model_cache_from_store`
