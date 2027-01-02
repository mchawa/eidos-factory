---
type: tech/contract
id: CTR-SVC-EMBED
title: "Eidos Factory Internal Embedding Service HTTP Contract"
status: active
version: "1.1.0"
container: CNT-SVC-EMBED
specification_file: "apps/svc-embed/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory Internal Embedding Service HTTP Contract

## Authentication & Network Isolation
- **Internal Service Bearer (`internalBearer`)**: Constant-time Bearer verification against `EMBED_INTERNAL_TOKEN` (fails closed `401` with `WWW-Authenticate` when unset, missing, or invalid).
- **NetworkPolicy**: Reachable exclusively from `CNT-API-INDEX` and `CNT-WORKER-INDEXER` on TCP `8082`; zero PostgreSQL connectivity. Base manifests restrict egress to DNS and bundled RustFS `:9000` for air-gapped Harrier mode; deployments using `EMBED_BACKEND=openai_compat` against an external HTTPS endpoint apply a deployment egress rule permitting outbound TCP `443` (or the private upstream port).

## Endpoints
- `GET /healthz` — unauthenticated liveness probe (`200`, bound immediately even while `harrier` background model sync and worker warmup are running).
- `GET /readyz` — unauthenticated readiness probe (`ReadyResponse`) reporting additive `backend` (`harrier` | `openai_compat`), returning `200` when embeddings are disabled (`EMBED_ENABLED=false`, skipping model sync) or the active backend has at least one ready worker/concurrency slot (`workers_ready >= 1`; `openai_compat` skips S3/RustFS `model-manifest.json` sync completely, whereas `harrier` requires manifest verification when enabled), and `503` when enabled with zero ready workers/slots, during initial background startup, awaiting `model-manifest.json` seeding (auto-retrying with bounded exponential backoff + jitter in `harrier` mode), or after a model integrity verification failure.
- `GET /metrics` — Prometheus v0.0.4 text exposition metrics (request counts, latency histograms, queue depth, ready workers, worker restarts).
- `POST /v1/embed` — (`internalBearer`) encodes 1..16 texts (each up to 16384 chars, `is_query: bool = false`, `additionalProperties: false`, `256 KiB` serialized payload and body cap -> `413`/`400`) via the active embedding backend (`harrier` ONNX worker pool with single end-to-end request deadline or `openai_compat` HTTP upstream), returning L2-normalized little-endian float32 base64 vectors `{model_id, embedding_dim, embeddings_b64}` (`200`), `400` on invalid input or unknown fields, `503` when disabled, starting up, awaiting model seed, model integrity verification failed, weights/runtime unavailable, upstream provider error/rate-limit, or bounded pending queue overloaded (`Retry-After` emitted on queue overflow or upstream `429`/`503`), and `504` on request, queue wait, or upstream HTTP timeout (with worker kill and respawn in `harrier` mode).
