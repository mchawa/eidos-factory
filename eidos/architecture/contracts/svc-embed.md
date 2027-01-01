---
type: tech/contract
id: CTR-SVC-EMBED
title: "Eidos Factory Internal Embedding Service HTTP Contract"
status: active
version: "1.0.0"
container: CNT-SVC-EMBED
specification_file: "apps/svc-embed/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory Internal Embedding Service HTTP Contract

## Authentication & Network Isolation
- **Internal Service Bearer (`internalBearer`)**: Constant-time Bearer verification against `EMBED_INTERNAL_TOKEN` (fails closed `401` with `WWW-Authenticate` when unset, missing, or invalid).
- **NetworkPolicy**: Reachable exclusively from `CNT-API-INDEX` and `CNT-WORKER-INDEXER` on TCP `8082`; zero PostgreSQL connectivity.

## Endpoints
- `GET /healthz` — unauthenticated liveness probe (`200`).
- `GET /readyz` — unauthenticated readiness probe returning `200` when embeddings are disabled (`EMBED_ENABLED=false`, skipping model sync) or model manifest verification passed and at least one warm worker is ready (`workers_ready >= 1`), and `503` when enabled with zero ready workers, awaiting `model-manifest.json` seeding (auto-retrying in the background until verified), or after a model integrity verification failure.
- `GET /metrics` — Prometheus v0.0.4 text exposition metrics (request counts, latency histograms, queue depth, ready workers, worker restarts).
- `POST /v1/embed` — (`internalBearer`) encodes 1..16 texts (each up to 16384 chars, `is_query: bool = false`, `256 KiB` body cap -> `413`) via the isolated `/opt/eidos` Harrier ONNX worker pool, returning `{model_id, embedding_dim, embeddings_b64}` (`200`), `400` on invalid input, `503` when disabled, awaiting model seed, model integrity verification failed, weights unavailable, or bounded pending queue overloaded (`Retry-After: 1`), and `504` on request timeout (with worker kill and respawn).
