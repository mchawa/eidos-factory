---
type: tech/contract
id: CTR-API-INDEX
title: "Eidos Factory API Index HTTP Contract"
status: active
version: "1.1.0"
container: CNT-API-INDEX
specification_file: "apps/api-index/openapi.yaml"
protocol: openapi
---
# Contract: Eidos Factory API Index HTTP Contract

## Authentication Model
- **Read-or-Admin Bearer (`readOrAdminBearer`)**: Accepts DB-managed SHA-256 `api_tokens` (`read` or `admin` role, verifying expiry/revocation in constant time) or bootstrap `ADMIN_API_TOKEN`. Missing/invalid/expired/revoked tokens return `401`; out-of-scope repository access returns `403`.
- **Admin-Only Bearer (`adminBearer`)**: Accepts `admin` DB tokens or bootstrap `ADMIN_API_TOKEN`; `read` tokens receive `403`. All mutating `/v1/admin/*` endpoints record append-only `audit_events` attributed to `X-Eidos-Actor` or the principal label.
- **Forge Push Webhooks**: Authenticated via `X-Hub-Signature-256` (`githubSignature`) or `X-Gitlab-Token` (`gitlabToken`) resolved via `validate_secret_env_ref` + `ALLOWED_SECRET_ENVS`.

## Probes & Telemetry
- `GET /healthz` — unauthenticated DB-fault-tolerant liveness probe (`200`).
- `GET /readyz` — unauthenticated readiness probe returning `200` when PostgreSQL and `SnapshotStore` are healthy (reporting optional `svc-embed` health separately) or `503` otherwise.
- `GET /metrics` — Prometheus v0.0.4 text exposition metrics.

## Client Endpoints
- `GET /v1/repos` — (`readOrAdminBearer`) lists enabled repositories authorized for the caller token (`all_repos` or `selected_repos`) with latest snapshot summary metadata.
- `GET /v1/repos/{repo_id}/index-snapshot` — (`readOrAdminBearer`) downloads an immutable compressed SQLite `index.db` snapshot (`?sha=latest|<hex>&encoding=zstd|gzip`), enforcing repository scope (`403`), evaluating `If-None-Match` (`304`) prior to generating any `302` presigned S3/RustFS redirect (`Cache-Control: private, no-store`), and emitting `ETag` plus all 9 integrity/schema headers (`X-Eidos-Repo-Id`, `X-Eidos-Commit-Sha`, `X-Eidos-Snapshot-Sha256`, `X-Eidos-Snapshot-Wire-Sha256`, `X-Eidos-Snapshot-Encoding`, `X-Eidos-Snapshot-Uncompressed-Bytes`, `X-Eidos-Schema-Version`, `X-Eidos-Embedding-Schema-Version`, `X-Eidos-Has-Embeddings`) on `200`, `302`, and `304`. Strictly read-only (non-GET writes rejected `405`).
- `POST /v1/repos/{repo_id}/portal/ticket` — (`readOrAdminBearer`) mints a short-lived HMAC-SHA256 capability ticket (optional `sha`, zero API tokens in URLs) strictly scoped to `(repo_id, portal_prefix, exp)`.
- `GET /v1/repos/{repo_id}/portal` / `GET /v1/repos/{repo_id}/portal/{asset_path}` — (`readOrAdminBearer`; `HEAD` also supported via `head_object` metadata short-circuit without streaming body bytes) checks repo existence and `effective_portal_enabled` (`404` when disabled) before redirecting to trailing slash (`302`), and streams static portal bundle assets from RustFS with raw-path traversal rejection (`400`), MIME allowlist (`404`), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: cross-origin`, `Access-Control-Allow-Origin: *` (no credentials), `Cache-Control: private, max-age=31536000, immutable` on hashed assets (`private, no-store` otherwise), and HTML `Content-Security-Policy: sandbox allow-scripts; ...` (omitting `allow-same-origin`, preferring `public_api_url` origin before proxy-aware request origin).
- `GET /v1/portal/{ticket}` / `GET /v1/portal/{ticket}/{asset_path}` — cookie-free capability-authenticated portal endpoints (`HEAD` also supported via `head_object`) enforcing live `repo.enabled` + effective `portal_enabled` revocation checks on every request with identical traversal, MIME, caching, and CSP sandbox headers, and redacting `/v1/portal/<ticket>` in `uvicorn.access` logs.
- `POST /v1/embed` — (`readOrAdminBearer`) enforces per-token rate limiting (`429` + `Retry-After`) and `256 KiB` body cap (`413`), validates `texts` (1..16 strings up to 16384 chars) and `is_query`, and proxies to internal `svc-embed` using `EMBED_INTERNAL_TOKEN` (never leaking client tokens), propagating `503`/`504` gracefully.

## Push Webhooks
- `POST /webhooks/github` — bounded (`1 MiB` -> `413`) GitHub push webhook receiver verifying `X-Hub-Signature-256` (`401`), ignoring tags/deletions/non-default pushes (`200`), and coalescing default-branch pushes into PostgreSQL `index_jobs` (`202`).
- `POST /webhooks/gitlab` — bounded (`1 MiB` -> `413`) GitLab push webhook receiver verifying `X-Gitlab-Token` (`401`), ignoring tags/deletions/non-default pushes (`200`), and coalescing default-branch pushes into PostgreSQL `index_jobs` (`202`).

## Operator Admin Endpoints (`/v1/admin/*`, `adminBearer`)
- `GET /v1/admin/overview` — aggregated platform counts (`repos`, `snapshots`, `jobs`, `tokens`), live DB/storage/`svc-embed` health, and active `server_settings`.
- `GET /v1/admin/repos` — paginated repository list (`q`, `forge`, `enabled`, `limit`, `offset`) with latest snapshot and active job summaries.
- `POST /v1/admin/repos` — registers a single repository (HTTPS-only `clone_url`, env-var secret refs only).
- `POST /v1/admin/repos/bulk` — atomically upserts up to 500 repositories (`2 MiB` cap) with optional `trigger_rebuild`.
- `GET /v1/admin/repos/{repo_id}` — returns repository detail, active job, and recent snapshots.
- `PATCH /v1/admin/repos/{repo_id}` — partially updates repository settings (HTTPS-only `clone_url`, env-var refs only).
- `DELETE /v1/admin/repos/{repo_id}` — deletes a repository and cascades its snapshots, jobs, and token bindings.
- `POST /v1/admin/repos/{repo_id}/rebuild` — enqueues or coalesces an administrative rebuild job (`202`).
- `GET /v1/admin/jobs` — lists indexing jobs filtered by `status` or `repo_id`.
- `GET /v1/admin/jobs/{job_id}` — returns single job detail.
- `POST /v1/admin/jobs/{job_id}/retry` — retries a `failed` or `cancelled` job via coalescing enqueue (`202`, or `409` on invalid state).
- `POST /v1/admin/jobs/{job_id}/cancel` — cancels a `queued` or `running` job (`200`, or `409` if already terminal).
- `GET /v1/admin/tokens` — lists DB-managed API tokens without hashes or plaintext values.
- `POST /v1/admin/tokens` — creates a SHA-256 hashed scoped API token returning `plaintext_token` strictly once (`201`; rejects `admin` + `selected_repos` with `400`).
- `DELETE /v1/admin/tokens/{token_id}` — idempotently revokes an API token (`200`).
- `GET /v1/admin/settings` — retrieves global `server_settings`.
- `PUT /v1/admin/settings` — updates global `server_settings` with strict bounds validation.
- `GET /v1/admin/audit` — queries append-only operational `audit_events` (`actor`, `action`, `target_type`, `limit`, `offset`).
