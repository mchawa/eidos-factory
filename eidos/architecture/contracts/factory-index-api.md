---
type: tech/contract
id: CTR-FACTORY-INDEX-API
title: "Eidos Factory Index Service HTTP API Contract"
status: active
version: "0.1.0"
container: CNT-FACTORY-INDEX-SERVICE
specification_file: "apps/index-service/src/index_service/api/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory Index Service HTTP API Contract

## Authentication Model
- **Read-or-Admin Bearer (`readOrAdminBearer`)**: Accepts either read-only `INDEX_READ_TOKEN` or administrative `FACTORY_API_TOKEN` (verified in constant time; missing/invalid returns `401`). Grants read/query/embed access (`GET /v1/repos`, `GET /v1/repos/{repo_id}/index-snapshot`, `POST /v1/embed`, `POST /v1/context`, `POST /v1/blast-radius`).
- **Admin-Only Bearer (`adminBearer`)**: Accepts `FACTORY_API_TOKEN` only; `INDEX_READ_TOKEN` is rejected with HTTP `403`, and missing/invalid tokens return `401`. Protects `POST /v1/repos/{repo_id}/index-snapshot/rebuild`, `GET /v1/admin/config`, and `PUT /v1/admin/config`.
- **Direct Push Webhooks**: Authenticated via forge-native signatures (`X-Hub-Signature-256` on GitHub, `X-Gitlab-Token` on GitLab) resolved from per-repo `webhook_secret_env` environment variables.

## Endpoints
- `GET /healthz` — unauthenticated liveness and readiness probe returning `status`, `service`, `repo_count`, `embeddings_enabled`, and `embeddings_ready`.
- `GET /v1/repos` — (`readOrAdminBearer`) lists configured repositories and their latest immutable snapshot metadata.
- `GET /v1/repos/{repo_id}/index-snapshot` — (`readOrAdminBearer`) streams a read-only compressed SQLite `index.db` snapshot (`?sha=latest|<hex>&encoding=zstd|gzip`, supporting `If-None-Match` / `304`) with integrity and schema headers: `ETag`, `X-Eidos-Repo-Id`, `X-Eidos-Commit-Sha`, `X-Eidos-Snapshot-Sha256`, `X-Eidos-Snapshot-Wire-Sha256`, `X-Eidos-Snapshot-Encoding`, `X-Eidos-Snapshot-Uncompressed-Bytes`, `X-Eidos-Schema-Version`, `X-Eidos-Embedding-Schema-Version`, and `X-Eidos-Has-Embeddings`. Strictly read-only (no upload/writeback routes).
- `POST /v1/repos/{repo_id}/index-snapshot/rebuild` — (`adminBearer`, `INDEX_READ_TOKEN` rejected `403`) triggers an idempotent bounded-queue snapshot rebuild (`sha`, `branch`, `wait`), returning `200` (when `wait=true`), `202` (queued/in-flight), `409` (indexing disabled), or `429` (queue full).
- `POST /v1/embed` — (`readOrAdminBearer`) computes Harrier ONNX embeddings via the isolated `/opt/eidos` stdio worker (`texts` `1..16` strings up to `16384` chars, `is_query: true|false`, `256 KiB` body cap -> `413`), returning `model_id`, `embedding_dim`, and base64-encoded little-endian float32 `embeddings_b64`, or graceful `503` when disabled or weights are unavailable.
- `GET /v1/admin/config` — (`adminBearer`, `INDEX_READ_TOKEN` rejected `403`) returns active sanitized multi-repo configuration (env-var refs only; zero raw secrets) and live repository snapshot status.
- `PUT /v1/admin/config` — (`adminBearer`, `INDEX_READ_TOKEN` rejected `403`) updates global index settings (`enable_embeddings`, `history_depth`, `max_snapshots`, `poll_interval_seconds`) and multi-repo entries, persisting atomically to `<snapshot_dir>/admin_config.json` (`0o600`).
- `POST /webhooks/github` — direct GitHub push webhook receiver (`X-Hub-Signature-256`, `X-GitHub-Event`) for standalone Remote Index Only deployments; filters default-branch pushes (ignoring tags and branch deletions) and queues an idempotent rebuild (`202`, `200` ignored, `401` invalid HMAC, `404` unconfigured repo, `429` queue full).
- `POST /webhooks/gitlab` — direct GitLab Push Hook webhook receiver (`X-Gitlab-Token`, `X-Gitlab-Event`) for standalone Remote Index Only deployments; filters default-branch pushes and queues an idempotent rebuild (`202`, `200` ignored, `401` invalid token, `404` unconfigured repo, `429` queue full).
- `POST /v1/context` — (`readOrAdminBearer`) executes read-only `eidos context --json` against a repository worktree (optional `repo_id`, `sha`, `files`, `component`/`components`, `tier`).
- `POST /v1/blast-radius` — (`readOrAdminBearer`) executes read-only `eidos index blast-radius --json` against a repository worktree (optional `repo_id`, `sha`, required `target`, `depth`, `min_confidence`).
