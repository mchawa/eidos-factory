# `svc-embed` Reference

## Package layout

| Path | Responsibility |
| --- | --- |
| `config/.env.example` | Canonical PostgreSQL-free environment template for `svc-embed` |
| `scripts/` | Service helper scripts directory (reserved; `.gitkeep` — no database migrations) |
| `src/svc_embed/config/settings.py` | Pydantic v2 `SvcEmbedSettings` and `load_svc_embed_settings` environment loader |
| `src/svc_embed/services/harrier.py` | `HarrierEmbeddingEngine`, `HarrierArtifactError`, `HARRIER_*` constants, dead-GQA pruning, direct `httpx` artifact downloader, and `python -m svc_embed.services.harrier` stdio worker |
| `src/svc_embed/services/pool.py` | `EmbeddingWorkerPool`, `EmbeddingPoolError`, `EmbeddingPoolOverloadedError`, `create_pool_from_env` |
| `src/svc_embed/services/model_sync.py` | `ModelSyncResult`, `ModelManifest`, `ModelManifestFile`, `ModelIntegrityError`, SHA-256 manifest-verified RustFS/S3 `sync_model_cache_from_store` |
| `src/svc_embed/services/model_seed.py` | `ModelSeedResult`, `ModelSeedError`, `seed_model_to_store`, idempotent `python -m svc_embed.services.model_seed` entrypoint (payload-first, `model-manifest.json`-last) |
| `src/svc_embed/api/schemas.py` | Pydantic v2 request/response models (`EmbedRequest`, `EmbedResponse`, `HealthResponse`, `ReadyResponse`) |
| `src/svc_embed/api/app.py` | FastAPI ASGI app (`build_svc_embed_app`, `serve_svc_embed`) with `orjson` JSON responses, constant-time Bearer auth, bounded body reader, and Prometheus metrics |
| `openapi.yaml` | OpenAPI 3.1 contract (`CTR-SVC-EMBED`, version `1.0.0`) |
| `src/svc_embed/__main__.py` | `python -m svc_embed` stdlib `argparse` entrypoint invoking `serve_svc_embed` |
| `Dockerfile` | `python:3.14-slim-bookworm` container running `onnxruntime`, `tokenizers`, and `numpy` directly in `svc-embed`'s venv (`USER 1000:1000`, zero `eidos-ai`) |
| `tests/test_harrier.py` | Unit tests for `harrier.py` query formatting, GQA pruning, `tokenizers` 0.x/1.x config, `httpx` download guards, and stdio worker protocol |
| `tests/test_svc_embed.py` | Unit tests and `INV-EMBED-SVC-DB-FREE-AND-AUTH` / `INV-EMBED-POOL-ISOLATED-RECOVERY` invariant bindings |
| `tests/test_model_seed.py` | Model seeding, manifest validation, path traversal/symlink guards, and `INV-EMBED-MODEL-SEED-INTEGRITY` invariant binding |

## HTTP endpoints (`CTR-SVC-EMBED`)

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `GET` | `/healthz` | None | Always-up liveness probe (`200`) |
| `GET` | `/readyz` | None | Readiness probe (`200` if `EMBED_ENABLED=false` or model integrity passed and `workers_ready >= 1`, else `503`) |
| `GET` | `/metrics` | None | Prometheus text exposition (`0.0.4`) |
| `POST` | `/v1/embed` | Internal Bearer (`EMBED_INTERNAL_TOKEN`) | Encode 1..16 texts (`<= 16384` chars, `256 KiB` body cap) into base64 little-endian float32 vectors |

## Environment variables

`svc-embed` never connects to PostgreSQL and never reads `DATABASE_URL`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `EMBED_INTERNAL_TOKEN` | *(required; fail-closed)* | Shared internal Bearer token checked in constant time on `POST /v1/embed` |
| `EMBED_ENABLED` | `true` | Enable or disable warm Harrier ONNX workers (`false` skips model sync, returns `200` on `/readyz`, and `503` on `/v1/embed`) |
| `EMBED_WORKERS` | `2` | Number `K` of warm persistent `python -m svc_embed.services.harrier` worker subprocesses |
| `EMBED_MAX_QUEUE_DEPTH` | `32` | Maximum pending requests waiting for an idle worker before fail-fast `503` + `Retry-After: 1` |
| `EMBED_STARTUP_TIMEOUT_SECONDS` | `120` | Subprocess launch and JSON readiness handshake timeout |
| `EMBED_REQUEST_TIMEOUT_SECONDS` | `30` | Per-request embed timeout (`504` + kill and background respawn) |
| `EMBED_MODEL_SYNC_RETRY_SECONDS` | `5` | Background retry interval while awaiting `model-manifest.json` seeding or RustFS readiness |
| `EIDOS_SEMANTIC_MODEL_DIR` | `/models` | Local directory containing Harrier ONNX model artifacts |
| `EIDOS_SEMANTIC_VARIANT` | `quantized` | Model precision variant passed via `--variant` and `model_seed` (validated against `model-manifest.json`) |
| `HF_HUB_OFFLINE` | `1` (Compose/K8s) | When `1`, runs air-gapped and requires SHA-256 `model-manifest.json` verification when `EMBED_MODEL_S3_PREFIX` is set |
| `EMBED_MODEL_S3_PREFIX` | *(unset)* | Optional RustFS/S3 object prefix seeded by `model_seed` and synced into `EIDOS_SEMANTIC_MODEL_DIR` on startup |
| `EMBED_SEED_LOCAL_DIR` | *(unset)* | Optional pre-staged local directory for `model_seed` offline imports |
| `EMBED_SEED_STAGING_DIR` | temp dir | Optional working directory for direct HTTPS Harrier ONNX downloads during `model_seed` |
| `EMBED_SEED_STORAGE_WAIT_SECONDS` | `120` | Max seconds `model_seed` retries `ensure_bucket()` while object storage boots (`0` fails immediately) |
| `LOG_LEVEL` | `INFO` | Structured JSON log level |

## Prometheus metrics

- `svc_embed_requests_total{status}` — total `POST /v1/embed` HTTP requests by status code.
- `svc_embed_request_duration_seconds{status}` — latency histogram for `POST /v1/embed`.
- `svc_embed_texts_total{mode}` — total texts encoded labeled by `"query"` or `"document"`.
- `svc_embed_queue_depth` — current pending waiter count.
- `svc_embed_queue_rejected_total` — requests rejected immediately when the bounded queue is full.
- `svc_embed_workers_ready` / `svc_embed_workers_total` — alive ready workers vs configured pool size `K`.
- `svc_embed_worker_restarts_total` — total worker respawns after crash or timeout.
- `svc_embed_model_sync_status` — model cache sync status gauge (`1` synced or disabled, `0` awaiting seed or transient retry, `-1` hard integrity error latched fail-closed).
