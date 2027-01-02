---
type: tech/contract
id: CTR-API-INDEX
title: "Eidos Factory API Index HTTP Contract"
status: active
version: "1.2.0"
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
- `GET /v1/repos` — (`readOrAdminBearer`) lists enabled repositories authorized for the caller token (`all_repos` or `selected_repos`) with `tracked_branches`, default-branch `latest_snapshot`, per-branch `branch_snapshots` summaries (each including `has_portal`), and optional `available_snapshots` summaries (`commit_sha`, `schema_version`, `embedding_schema_version`, `has_embeddings`, `built_at`), deduplicated per `(commit_sha, schema_version)`, ordered newest to oldest, and bounded by effective `max_snapshots` (preserving `is_latest`; omits all internal credential refs including `token_env`, `github_app_*`, `credential_profile_id`, and `webhook_secret_env`).
- `GET /v1/repos/{repo_id}/index-snapshot` — (`readOrAdminBearer`) downloads an immutable compressed SQLite `index.db` snapshot (`?sha=latest|<hex>&branch=<name>&encoding=zstd|gzip&schema_version=<ver>`; omitted/blank `branch` defaults strictly to `repo.default_branch` for `sha=latest`, and prefers `repo.default_branch` on tie before falling back to newest `built_at` for pinned `sha`), enforcing repository scope (`403`), evaluating `If-None-Match` (`304`) prior to generating any `302` presigned S3/RustFS redirect (`Cache-Control: private, no-store`), preserving `Cache-Control: public, max-age=31536000, immutable` on pinned-SHA `200` responses (shared caches/CDNs in front of `api-index` must enforce Bearer authentication and repository-scope checks or avoid caching authenticated responses across principals), and emitting `ETag` plus all 10 integrity/branch/schema headers (`X-Eidos-Repo-Id`, `X-Eidos-Branch`, `X-Eidos-Commit-Sha`, `X-Eidos-Snapshot-Sha256`, `X-Eidos-Snapshot-Wire-Sha256`, `X-Eidos-Snapshot-Encoding`, `X-Eidos-Snapshot-Uncompressed-Bytes`, `X-Eidos-Schema-Version`, `X-Eidos-Embedding-Schema-Version`, `X-Eidos-Has-Embeddings`) on `200`, `302`, and `304`. All `404` responses emit `Cache-Control: no-store`; snapshot-miss `404` responses for authorized enabled repositories include deduplicated `available_snapshots` for closest merge-base fallback (omitted when the repository itself is missing/disabled, and excluding the requested snapshot row when its backing artifact is missing from object storage on direct stream requests). Strictly read-only (non-GET writes rejected `405`).
- `GET /v1/repos/{repo_id}/snapshots` — (`readOrAdminBearer`) enforces `require_repo_access` before repo lookup (`403`, `404` on missing/disabled repo, `Cache-Control: no-store`), accepts optional `?branch=<name>`, `?has_portal=true|false`, and `?limit=<1..100>` (default `25`), and returns retained snapshots ordered newest-first (`id`, `branch`, `commit_sha`, `is_latest`, `schema_version`, `embedding_schema_version`, `has_embeddings`, `built_at`, `has_portal`, `portal_built_at`, `portal_warning`) while omitting internal object-storage keys and `portal_prefix`.
- `POST /v1/repos/{repo_id}/portal/ticket` — (`readOrAdminBearer`) mints a short-lived HMAC-SHA256 capability ticket (optional `branch` validated via `validate_branch_name` and optional `sha` accepting `"latest"` or hex commit SHA; zero API tokens in URLs) strictly scoped to `(repo_id, portal_prefix, exp)`, returning `branch`, `commit_sha`, and `portal_built_at` alongside ticket metadata.
- `GET /v1/repos/{repo_id}/portal` / `GET /v1/repos/{repo_id}/portal/{asset_path}` — (`readOrAdminBearer`; `HEAD` also supported via `head_object` metadata short-circuit without streaming body bytes) accepts optional `?branch=<name>` and `?sha=<latest|hex>`, checks repo existence and `effective_portal_enabled` (`404` when disabled) before redirecting to trailing slash (`302`, preserving validated query parameters), and streams static portal bundle assets from RustFS with raw-path traversal rejection (`400`), MIME allowlist (`404`), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: cross-origin`, `Access-Control-Allow-Origin: *` (no credentials), `Cache-Control: private, max-age=31536000, immutable` on hashed assets (`private, no-store` otherwise), and HTML `Content-Security-Policy: sandbox allow-scripts; ...` (omitting `allow-same-origin`, preferring `public_api_url` origin before proxy-aware request origin).
- `GET /v1/portal/{ticket}` / `GET /v1/portal/{ticket}/{asset_path}` — cookie-free capability-authenticated portal endpoints (`HEAD` also supported via `head_object`) enforcing live `repo.enabled` + effective `portal_enabled` revocation checks on every request with identical traversal, MIME, caching, and CSP sandbox headers, ignoring query-param branch/SHA overrides so tickets stay pinned to their signed `portal_prefix`, and redacting `/v1/portal/<ticket>` in `uvicorn.access` logs.
- `POST /v1/embed` — (`readOrAdminBearer`) enforces per-token rate limiting (`429` + `Retry-After`) and `256 KiB` body cap (`413`), validates `texts` (1..16 strings up to 16384 chars) and `is_query`, and proxies to internal `svc-embed` using `EMBED_INTERNAL_TOKEN` (never leaking client tokens), propagating `503`/`504` gracefully.

## Push Webhooks
- `POST /webhooks/github` — bounded (`1 MiB` -> `413`) GitHub push webhook receiver verifying `X-Hub-Signature-256` (`401`), ignoring tags/deletions/untracked branches (`200`), and coalescing pushes matching `tracked_branches` into PostgreSQL `index_jobs` per `(repo_id, branch)` (`202`).
- `POST /webhooks/gitlab` — bounded (`1 MiB` -> `413`) GitLab push webhook receiver verifying `X-Gitlab-Token` (`401`), ignoring tags/deletions/untracked branches (`200`), and coalescing pushes matching `tracked_branches` into PostgreSQL `index_jobs` per `(repo_id, branch)` (`202`).

## Operator Admin Endpoints (`/v1/admin/*`, `adminBearer`)
- `GET /v1/admin/overview` — aggregated platform counts (`repos`, `snapshots`, `jobs`, `tokens`), live DB/storage/`svc-embed` health, and active `server_settings`.
- `GET /v1/admin/credentials` — lists reusable Forge credential profiles (`forge`, `auth_kind`, `limit`, `offset`) with `repos_count` and `discovery_sources_count` (never exposes raw tokens or PEMs).
- `POST /v1/admin/credentials` — creates a `pat` or `github_app` Forge credential profile (SSRF-validated `api_base_url`, env-var / secret-file ref validation, raw PEM rejection; `201`, `409` on duplicate name, `400` on invalid forge/ref/XOR).
- `GET /v1/admin/credentials/{credential_id}` — returns single credential profile detail and usage counts.
- `PATCH /v1/admin/credentials/{credential_id}` — updates a credential profile (`forge` immutable; supports switching `auth_kind` and clearing optional fields via `null`/blank; `409` on duplicate name).
- `DELETE /v1/admin/credentials/{credential_id}` — deletes an unreferenced credential profile (`409 Conflict` when referenced by repos or discovery sources).
- `GET /v1/admin/repos` — paginated repository list (`q`, `forge`, `enabled`, `limit`, `offset`) with `tracked_branches`, default-branch `latest_snapshot`, per-branch `branch_snapshots`, backward-compatible `active_job`, page-scoped `active_jobs`, `auth_mode`, `credential_profile_id`/`credential_profile_name`/`credential_profile_auth_kind`, and non-secret inline credential references (`token_env`, `webhook_secret_env`, `github_app_*`).
- `POST /v1/admin/repos` — registers a single repository (HTTPS-only `clone_url`, optional `tracked_branches` exact/glob patterns defaulting to `[default_branch]`, env-var or allowed secret-file refs or `credential_profile_id` only; rejects raw PEM material, forge mismatch, non-GitHub App configs, and mixing `credential_profile_id` with inline `token_env`/`github_app_*`).
- `POST /v1/admin/repos/bulk` — atomically upserts up to 500 repositories (`2 MiB` cap) with optional `tracked_branches` (omitting `tracked_branches` preserves existing patterns on update while auto-syncing single-default repos), optional `credential_profile_id`, and `trigger_rebuild`.
- `GET /v1/admin/repos/{repo_id}` — returns repository detail including `tracked_branches`, `branch_snapshots`, `active_job`, `active_jobs`, `auth_mode`, `credential_profile_*` summary, and recent snapshots.
- `PATCH /v1/admin/repos/{repo_id}` — partially updates repository settings including `tracked_branches` and `credential_profile_id` (`RepoUpdateRequest`, validating merged profile vs inline PAT/GitHub App exclusivity, forge match, HTTPS-only `clone_url`, and env-var/secret-file refs only).
- `DELETE /v1/admin/repos/{repo_id}` — deletes a repository and cascades its snapshots, jobs, and token bindings.
- `POST /v1/admin/repos/{repo_id}/rebuild` — enqueues or coalesces an administrative rebuild job for `(repo_id, branch)` (`202`).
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
- `GET /v1/admin/discovery-sources` — lists GitHub Organization and GitLab Group auto-discovery sources (`forge`, `enabled`, `limit`, `offset`) with `auth_mode`, `credential_profile_*`, and `webhook_token_env`.
- `POST /v1/admin/discovery-sources` — creates a discovery source (env-var secret refs only, `credential_profile_id` mutually exclusive with `token_env`, optional least-privilege `webhook_token_env`, SSRF-checked `api_base_url`, ReDoS-safe regexes; `201`, `409` on duplicate `(forge, org_or_group)`, `400` on validation/profile errors).
- `GET /v1/admin/discovery-sources/{source_id}` — returns single discovery source detail and last sync counts.
- `PATCH /v1/admin/discovery-sources/{source_id}` — partially updates a discovery source (clearing nullable fields via `null`/blank; `forge`/`org_or_group` immutable).
- `DELETE /v1/admin/discovery-sources/{source_id}` — deletes a discovery source while preserving discovered repos (`discovery_source_id` set `NULL`), snapshots, and audit events.
- `POST /v1/admin/discovery-sources/{source_id}/sync` — marks `sync_requested_at = NOW()` and `next_sync_at = NOW()` for prompt leader-elected discovery execution (`202`).
