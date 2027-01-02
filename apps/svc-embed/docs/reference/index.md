# `svc-embed` Reference

## Package layout

| Path | Responsibility |
| --- | --- |
| `config/.env.example` | Canonical PostgreSQL-free environment template for `svc-embed` (Harrier ONNX + OpenAI-compatible HTTP settings) |
| `scripts/` | Service helper scripts directory (reserved; `.gitkeep` — no database migrations) |
| `src/svc_embed/config/settings.py` | Pydantic v2 `SvcEmbedSettings`, `EmbedBackendType`, `UpstreamEncodingFormat`, `DEFAULT_EMBED_BACKEND`, `DEFAULT_UPSTREAM_API_KEY_HEADER`, `DEFAULT_UPSTREAM_ENCODING_FORMAT`, and `load_svc_embed_settings` |
| `src/svc_embed/services/harrier.py` | `HarrierEmbeddingEngine`, `HarrierArtifactError`, `HARRIER_*` constants, dead-GQA pruning, direct `httpx` artifact downloader, and `python -m svc_embed.services.harrier` stdio worker |
| `src/svc_embed/services/pool.py` | `EmbeddingWorkerPool`, `EmbeddingPoolError`, `EmbeddingPoolOverloadedError`, `create_pool_from_env` |
| `src/svc_embed/services/openai_compat.py` | `OpenAICompatEmbedBackend`, `EmbedBatchResult`, `create_openai_compat_backend_from_env`, `DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES` (zero-SDK `httpx` + `orjson` OpenAI-compatible HTTP backend) |
| `src/svc_embed/services/model_sync.py` | `ModelSyncResult`, `ModelManifest`, `ModelManifestFile`, `ModelIntegrityError`, SHA-256 manifest-verified RustFS/S3 `sync_model_cache_from_store` (`harrier` mode only) |
| `src/svc_embed/services/model_seed.py` | `ModelSeedResult`, `ModelSeedError`, `seed_model_to_store`, idempotent `python -m svc_embed.services.model_seed` entrypoint (payload-first, `model-manifest.json`-last; `harrier` mode only) |
| `src/svc_embed/api/schemas.py` | Pydantic v2 request/response models (`EmbedRequest`, `EmbedResponse`, `HealthResponse`, `ReadyResponse` with additive `backend`) |
| `src/svc_embed/api/app.py` | FastAPI ASGI app (`build_svc_embed_app`, `serve_svc_embed`) with `orjson` JSON responses, constant-time Bearer auth, bounded body reader, and Prometheus metrics |
| `openapi.yaml` | OpenAPI 3.1 contract (`CTR-SVC-EMBED`, version `1.1.0`) |
| `src/svc_embed/__main__.py` | `python -m svc_embed` stdlib `argparse` entrypoint invoking `serve_svc_embed` |
| `Dockerfile` | `python:3.14-slim-bookworm` container running `onnxruntime`, `tokenizers`, and `numpy` directly in `svc-embed`'s venv (`USER 1000:1000`, zero `eidos-ai`) |
| `tests/test_harrier.py` | Unit tests for `harrier.py` query formatting, GQA pruning, `tokenizers` 0.x/1.x config, `httpx` download guards, and stdio worker protocol |
| `tests/test_openai_compat.py` | Unit/ASGI tests for `OpenAICompatEmbedBackend` and `INV-EMBED-OPENAI-COMPAT-CONTRACT` invariant binding |
| `tests/test_svc_embed.py` | Unit tests and `INV-EMBED-SVC-DB-FREE-AND-AUTH` / `INV-EMBED-POOL-ISOLATED-RECOVERY` invariant bindings |
| `tests/test_model_seed.py` | Model seeding, manifest validation, path traversal/symlink guards, and `INV-EMBED-MODEL-SEED-INTEGRITY` invariant binding |

## HTTP endpoints (`CTR-SVC-EMBED` `1.1.0`)

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/healthz` | None | Always-up liveness probe (`200`) |
| `GET` | `/readyz` | None | Readiness probe reporting `backend` (`harrier` \| `openai_compat`), returning `200` if `EMBED_ENABLED=false` or the active backend has at least one ready worker/concurrency slot (and model integrity passed in `harrier` mode), else `503` |
| `GET` | `/metrics` | None | Prometheus text exposition (`0.0.4`) |
| `POST` | `/v1/embed` | Internal Bearer (`EMBED_INTERNAL_TOKEN`) | Encode 1..16 texts (`<= 16384` chars, `256 KiB` body cap) into L2-normalized base64 little-endian float32 vectors (`503` + `Retry-After` on queue overflow or upstream `429`/`503`; `504` on timeout) |

## Environment variables

`svc-embed` never connects to PostgreSQL and never reads `DATABASE_URL`.

### Core & backend selection

| Variable | Default | Applies To | Purpose |
| --- | --- | --- | --- |
| `EMBED_INTERNAL_TOKEN` | *(required; fail-closed)* | All | Shared internal Bearer token checked in constant time on `POST /v1/embed` |
| `EMBED_BACKEND` | `harrier` | All | Backend implementation: `harrier` (local warm Harrier ONNX worker pool) or `openai_compat` (OpenAI-compatible HTTP `/v1/embeddings` upstream; skips local ONNX and S3 model sync) |
| `EMBED_ENABLED` | `true` | All | Enable or disable embeddings (`false` skips model sync, returns `200` on `/readyz`, and `503` on `/v1/embed`) |
| `EMBED_WORKERS` | `2` | All | Number `K` of warm persistent `python -m svc_embed.services.harrier` subprocesses (also default for `EMBED_UPSTREAM_MAX_CONCURRENCY`) |
| `EMBED_MAX_QUEUE_DEPTH` | `32` | All | Maximum pending requests waiting for an idle worker/slot before fail-fast `503` + `Retry-After: 1` |
| `EMBED_REQUEST_TIMEOUT_SECONDS` | `30` | All | Per-request embed timeout (`504`; kills and respawns hung workers in `harrier` mode, aborts HTTP call in `openai_compat` mode) |
| `LOG_LEVEL` | `INFO` | All | Structured JSON log level |

### OpenAI-compatible HTTP backend (`EMBED_BACKEND=openai_compat`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `EMBED_UPSTREAM_URL` | *(required when enabled)* | Full `http://` or `https://` `/v1/embeddings` endpoint URL (allows query params such as Azure `?api-version=...`; rejects control chars, whitespace, `#` fragments, backslashes, and embedded `user:pass@`) |
| `EMBED_UPSTREAM_MODEL` | *(required when enabled)* | Upstream embedding model identifier sent as `"model"` and reported stably as `model_id` across `/readyz` and `/v1/embed` |
| `EMBED_UPSTREAM_API_KEY` | `""` | Optional upstream API key (printable ASCII `0x21..0x7E`; omit for unauthenticated Ollama/vLLM/TEI; redacted from logs, errors, and `repr`) |
| `EMBED_UPSTREAM_API_KEY_HEADER` | `Authorization` | HTTP header name carrying `EMBED_UPSTREAM_API_KEY` (`Authorization` sends `Bearer <key>`; other valid header tokens such as `api-key` send raw `<key>`; protocol headers blocked) |
| `EMBED_UPSTREAM_DIMENSIONS` | *(unset)* | Optional positive integer sent as `"dimensions"` in the upstream JSON request, validated against returned vectors, and reported immediately on `/readyz` |
| `EMBED_UPSTREAM_ENCODING_FORMAT` | `float` | Value sent as `"encoding_format"`: `float` (default), `base64`, or `none` (omits `encoding_format` for strict proxies) |
| `EMBED_UPSTREAM_MAX_CONCURRENCY` | `EMBED_WORKERS` (`2`) | Optional positive integer bounding concurrent in-flight upstream HTTP requests |
| `EMBED_QUERY_PREFIX` | `""` | Optional raw prefix prepended to `is_query=true` inputs (preserves trailing whitespace, e.g. `"query: "`) |
| `EMBED_DOC_PREFIX` | `""` | Optional raw prefix prepended to `is_query=false` inputs (preserves trailing whitespace, e.g. `"passage: "`) |

### Harrier ONNX & RustFS/S3 model cache (`EMBED_BACKEND=harrier`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `EMBED_STARTUP_TIMEOUT_SECONDS` | `120` | Subprocess launch and JSON readiness handshake timeout |
| `EMBED_ONNX_INTRA_OP_THREADS` | *(auto)* | Optional explicit ONNX Runtime / BLAS intra-op thread count per Harrier worker (`>= 1`; defaults to container cgroup v2/v1 CPU quota bounded by `os.cpu_count()` divided by `EMBED_WORKERS`, min `1`; `inter_op_num_threads` is fixed at `1`) |
| `EMBED_MODEL_SYNC_RETRY_SECONDS` | `5` | Initial background retry delay (bounded exponential backoff with jitter up to `60s`) while awaiting `model-manifest.json` seeding or RustFS readiness |
| `EIDOS_SEMANTIC_MODEL_DIR` | `/models` | Local directory containing Harrier ONNX model artifacts |
| `EIDOS_SEMANTIC_VARIANT` | `quantized` | Model precision variant passed via `--variant` and `model_seed` (validated against `model-manifest.json`) |
| `HF_HUB_OFFLINE` | `1` (Compose/K8s) | When `1`, runs air-gapped and fails closed when `EMBED_MODEL_S3_PREFIX` is set with missing/invalid storage env or unverified `model-manifest.json` |
| `EMBED_MODEL_S3_PREFIX` | *(unset)* | Optional RustFS/S3 object prefix seeded by `model_seed` and synced into `EIDOS_SEMANTIC_MODEL_DIR` on startup (skipped in `openai_compat` mode) |
| `EMBED_SEED_LOCAL_DIR` | *(unset)* | Optional pre-staged local directory for `model_seed` offline imports |
| `EMBED_SEED_STAGING_DIR` | temp dir | Optional working directory for direct HTTPS Harrier ONNX downloads during `model_seed` |
| `EMBED_SEED_STORAGE_WAIT_SECONDS` | `120` | Max seconds `model_seed` retries `ensure_bucket()` while object storage boots (`0` fails immediately) |

## Prometheus metrics

- `svc_embed_requests_total{status}` — total `POST /v1/embed` HTTP requests by status code.
- `svc_embed_request_duration_seconds{status}` — latency histogram for `POST /v1/embed`.
- `svc_embed_texts_total{mode}` — total texts encoded labeled by `"query"` or `"document"`.
- `svc_embed_queue_depth` — current pending waiter count.
- `svc_embed_queue_rejected_total` — requests rejected immediately when the bounded queue is full.
- `svc_embed_workers_ready` / `svc_embed_workers_total` — alive ready workers vs configured pool size `K` (or active/configured HTTP concurrency slots in `openai_compat` mode).
- `svc_embed_worker_restarts_total` — total worker respawns after crash or timeout (`harrier` mode).
- `svc_embed_model_sync_status` — model cache sync status gauge (`1` synced, disabled, or `openai_compat` skipped, `0` awaiting seed or transient retry, `-1` hard integrity error latched fail-closed).
