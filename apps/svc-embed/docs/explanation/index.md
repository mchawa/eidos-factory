# `svc-embed` Explanation

## Direct Harrier ONNX runtime (`POL-ZERO-LLM-SDKS`)

`svc-embed` installs `onnxruntime`, `tokenizers`, and `numpy` directly in `apps/svc-embed/pyproject.toml` with zero `eidos-ai` CLI wrapper and zero LLM SDKs anywhere in the workspace. `factory-core`, `api-index`, `worker-indexer`, and `web-console` never install or import ML, ONNX, or Hugging Face packages.

## Concurrent `K`-worker pool with bounded backpressure

Each worker in `EmbeddingWorkerPool` is an independent persistent `python -m svc_embed.services.harrier --model-dir <PATH>` subprocess invoked with `shell=False` and an allowlisted minimal environment (`PATH`, `HOME`, `TMPDIR`, `LANG`, `TERM`, plus `EIDOS_SEMANTIC_MODEL_DIR`, `EIDOS_SEMANTIC_VARIANT`, and optional `HF_HUB_OFFLINE`), stripping `EMBED_INTERNAL_TOKEN` and S3 credentials.

- **True concurrency**: idle workers are dispatched from a per-pool slot pool rather than serialized behind a single global pipe lock, so all `K` workers process batches in parallel.
- **Bounded memory & pipe safety**: each subprocess is spawned with a `4 MiB` `asyncio.StreamReader` limit (preventing `64 KiB` truncation failures on 16-item float32 batches) and a continuous background stderr drain bounded to a `4 KiB` ring buffer so verbose runtime logs cannot deadlock stdio pipes.
- **Backpressure & recovery**: when all `K` workers are busy, up to `EMBED_MAX_QUEUE_DEPTH` callers wait in FIFO order; additional callers fail fast with HTTP `503` and `Retry-After: 1`. Mid-request worker crashes trigger automatic respawn and a single transparent retry, while per-request timeouts (`EMBED_REQUEST_TIMEOUT_SECONDS`) return HTTP `504`, kill the hung subprocess, and respawn a clean replacement asynchronously.

## Stateless, DB-free trust boundary

`svc-embed` never imports `factory_core.db` or reads `DATABASE_URL`. In Kubernetes deployments, `NetworkPolicy` restricts TCP `8082` ingress strictly to `api-index` and `worker-indexer`, and `POST /v1/embed` enforces constant-time Bearer verification against `EMBED_INTERNAL_TOKEN` (failing closed with `401` whenever the token is unset).
