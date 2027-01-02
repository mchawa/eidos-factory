# `svc-embed` Explanation

## Two backends behind one internal contract (`POL-ZERO-LLM-SDKS`)

`svc-embed` serves a single internal HTTP contract (`CTR-SVC-EMBED` `1.1.0`) backed by either:

- **`EMBED_BACKEND=harrier` (default)** — installs `onnxruntime`, `tokenizers`, and `numpy` directly in `apps/svc-embed/pyproject.toml` with zero `eidos-ai` CLI wrapper and zero LLM SDKs anywhere in the workspace. `factory-core`, `api-index`, `worker-indexer`, and `web-console` never install or import ML, ONNX, or Hugging Face packages.
- **`EMBED_BACKEND=openai_compat`** — forwards `POST /v1/embed` batches to any OpenAI-compatible `/v1/embeddings` HTTP endpoint (OpenAI, Azure OpenAI, Google Gemini OpenAI-compat, Ollama, vLLM, Hugging Face TEI, or an internal enterprise gateway) using strictly `httpx`, `orjson`, and Python stdlib (`math`, `struct`, `base64`). Zero LLM SDK packages (`openai`, `anthropic`, `langchain`, `litellm`, etc.) are installed or imported, preserving `POL-ZERO-LLM-SDKS` completely.

When `EMBED_BACKEND=openai_compat` is active, `svc-embed` skips local ONNX worker startup, `/models` access, and RustFS/S3 `model_sync` completely—neither S3 credentials nor `model-seed` are needed on `svc-embed`.

## Concurrent `K`-worker pool (`harrier`) vs. bounded HTTP concurrency (`openai_compat`)

### Local Harrier ONNX worker pool (`EMBED_BACKEND=harrier`)

Each worker in `EmbeddingWorkerPool` is an independent persistent `python -m svc_embed.services.harrier --model-dir <PATH>` subprocess invoked with `shell=False` and an allowlisted minimal environment (`PATH`, `HOME`, `TMPDIR`, `LANG`, `TERM`, plus `EIDOS_SEMANTIC_MODEL_DIR`, `EIDOS_SEMANTIC_VARIANT`, optional `HF_HUB_OFFLINE`, cgroup-aware `EMBED_ONNX_INTRA_OP_THREADS`/`OMP_NUM_THREADS`/`OPENBLAS_NUM_THREADS`/`MKL_NUM_THREADS`, and `TOKENIZERS_PARALLELISM=false`), stripping `EMBED_INTERNAL_TOKEN` and S3 credentials.

- **True concurrency**: idle workers are dispatched from a per-pool slot pool rather than serialized behind a single global pipe lock, so all `K` workers process batches in parallel with bounded per-worker ONNX intra-op threads and `inter_op_num_threads=1`.
- **Bounded memory & pipe safety**: each subprocess is spawned with a `4 MiB` `asyncio.StreamReader` limit (preventing `64 KiB` truncation failures on 16-item float32 batches) and a continuous background stderr drain bounded to a `4 KiB` ring buffer so verbose runtime logs cannot deadlock stdio pipes.
- **Non-blocking startup, backpressure & recovery**: Harrier model sync and worker warmup execute in a supervised background task so `/healthz` returns `200` immediately while `/readyz` returns `503` until ready. When all `K` workers are busy, up to `EMBED_MAX_QUEUE_DEPTH` callers wait in FIFO order; additional callers fail fast with HTTP `503` and `Retry-After: 1`. A single end-to-end deadline (`EMBED_REQUEST_TIMEOUT_SECONDS`) bounds queue wait, startup, and RPC (`504` + kill/respawn); mid-request worker crashes trigger automatic respawn and a single transparent retry, and dead-on-boot slots self-recover automatically via bounded backoff respawn.

### Model-agnostic OpenAI-compatible HTTP backend (`EMBED_BACKEND=openai_compat`)

`OpenAICompatEmbedBackend` exposes the same runtime lifecycle, bounded concurrency, and queue backpressure semantics as `EmbeddingWorkerPool`:

- **Concurrency & backpressure**: bounds in-flight upstream HTTP requests to `EMBED_UPSTREAM_MAX_CONCURRENCY` (defaulting to `EMBED_WORKERS`) with up to `EMBED_MAX_QUEUE_DEPTH` FIFO pending waiters; queue overflow fails fast with HTTP `503` and `Retry-After: 1`. Upstream `429`/`503` responses also map to HTTP `503` with a sanitized `Retry-After` header (`1..60s`), and timeouts map to HTTP `504`.
- **URL, redirect & secret hardening**: validates `EMBED_UPSTREAM_URL` to allow `http://`/`https://` URLs with query strings (such as Azure OpenAI `?api-version=...`) while rejecting control characters, whitespace, `#` fragments, backslashes, and embedded `user:pass@` credentials; disables HTTP redirects (`follow_redirects=False` on both `httpx.AsyncClient` and per-request calls) so `EMBED_UPSTREAM_API_KEY` is never leaked across redirects; validates API keys as printable ASCII (`0x21..0x7E`) and custom header names as safe HTTP tokens (blocking protocol header overrides); excludes `upstream_api_key` from `repr` and redacts raw and URL-encoded keys from all logs and error messages; and bounds upstream response streaming to `16 MiB` (`DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES`) to prevent memory exhaustion.
- **Strict vector normalization & contract parity**: prepends raw `EMBED_QUERY_PREFIX` (when `is_query=true`) or `EMBED_DOC_PREFIX` (when `is_query=false`) without stripping trailing whitespace; supports both JSON float arrays (rejecting booleans) and `encoding_format="base64"` float32 responses; verifies every index `0..N-1` is present exactly once (sorting out-of-order `data[].index` responses), enforces consistent `dim >= 1` (matching `EMBED_UPSTREAM_DIMENSIONS` when set and latching `embedding_dim` across calls), rejects `NaN`/`Inf`, L2-normalizes each vector in stdlib Python, packs little-endian `float32` base64, and reports a stable `model_id` (`EMBED_UPSTREAM_MODEL`) across both `/readyz` and `/v1/embed`.

## Stateless, DB-free trust boundary

`svc-embed` never imports `factory_core.db` or reads `DATABASE_URL`. In Kubernetes deployments, `NetworkPolicy` restricts TCP `8082` ingress strictly to `api-index` and `worker-indexer`, and `POST /v1/embed` enforces constant-time Bearer verification against `EMBED_INTERNAL_TOKEN` (failing closed with `401` whenever the token is unset). In `openai_compat` mode, `EMBED_UPSTREAM_API_KEY` is scoped exclusively to `svc-embed` and never exposed to `api-index`, `worker-indexer`, `web-console`, or developer clients.
