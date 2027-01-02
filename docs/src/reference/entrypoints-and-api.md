# Entrypoints & HTTP APIs

## Direct Module Entrypoints

Each Python service and database migrator launches directly via `python -m` using stdlib `argparse`. Repository, token, and settings management live in the HTTP Admin API and Web Console.

```bash
python -m api_index.db.migrate [--revision head] [--database-url-env DATABASE_URL] [--sql]
python -m worker_indexer.db.migrate [--revision head] [--database-url-env DATABASE_URL] [--sql]
python -m api_index [--host 127.0.0.1] [--port 8081]
python -m svc_embed [--host 127.0.0.1] [--port 8082]
python -m worker_indexer [--host 127.0.0.1] [--port 8083]
```

Per-service operational scripts under `apps/<service>/scripts/`:

```bash
# Run migrations (with bounded DB/S3 retry loop; used by Compose and Kubernetes Jobs)
apps/api-index/scripts/migrate.sh
apps/worker-indexer/scripts/migrate.sh

# Autogenerate a new SQLModel-derived Alembic revision
apps/api-index/scripts/makemigrations.sh "describe schema change"
apps/worker-indexer/scripts/makemigrations.sh "describe schema change"
```

*(Direct Alembic invocation is also supported per service via `alembic -c apps/api-index/alembic/alembic.ini upgrade head` and `alembic -c apps/worker-indexer/alembic/alembic.ini upgrade head`.)*

*(Container `CMD`s bind `--host 0.0.0.0`; local defaults bind `127.0.0.1` for safety.)*

---

## `api-index` HTTP API (`CTR-API-INDEX` `1.3.0`, `:8081`)

Built with **FastAPI**, **Pydantic v2**, and **`orjson`**. Canonical OpenAPI 3.1 schema: `apps/api-index/openapi.yaml` (`32` paths / `47` operations).

### Client Endpoints (`read` or `admin` Bearer Token)

| Method & Path | Description |
| :--- | :--- |
| `GET /v1/repos` | List enabled repositories authorized for the calling token with `tracked_branches`, default-branch `latest_snapshot`, untruncated per-branch `branch_snapshots` (each nested snapshot object carries `has_portal`, `portal_prefix`, `portal_built_at`, and `portal_warning` — not top-level sibling fields on the repository object), and bounded newest-first `available_snapshots` (deduplicated per `(commit_sha, schema_version)`) |
| `GET /v1/repos/{repo_id}/index-snapshot` | Pull immutable SQLite snapshot (`?sha=latest\|<hex>&branch=<name>&encoding=zstd\|gzip&schema_version=<ver>`); omitted `branch` defaults strictly to `repo.default_branch` for `sha=latest` and prefers `repo.default_branch` on ties for pinned `sha`; supports `If-None-Match` (`304`), `200` stream (`Cache-Control: private, max-age=31536000, immutable` on pinned SHA, `no-cache` on `latest`, with `Vary: Authorization` across `200`/`302`/`304`), `302` presigned redirect + `ETag`, `X-Eidos-Branch`, and all `X-Eidos-*` headers, and `404` `available_snapshots` filtered by requested `branch`/`schema_version` (`Cache-Control: no-store`) on snapshot miss |
| `GET /v1/repos/{repo_id}/snapshots` | List retained snapshot history ordered newest-first (`?branch=<name>&has_portal=true\|false&limit=<1..100>`, default `25`, `Cache-Control: no-store`); enforces repo scope before lookup (`403`, `404` missing/disabled) and omits internal `portal_prefix` and object-storage keys |
| `POST /v1/repos/{repo_id}/portal/ticket` | Mint short-lived HMAC-SHA256 signed portal ticket (optional `branch` and `sha` accepting `"latest"` or hex commit SHA, clamping `exp` to issuing token expiry and failing closed `503` when signing secrets are unset) for authorized repository with portal enabled, returning `branch`, `commit_sha`, and `portal_built_at` (`404` when missing/disabled/unbuilt, `403` when unauthorized) |
| `GET /v1/repos/{repo_id}/portal` (`HEAD`) | Validate optional `?branch=`/`?sha=`, check repository existence and `effective_portal_enabled` (`404` if missing/disabled), then redirect (`302`) to `/v1/repos/{repo_id}/portal/` preserving validated query parameters |
| `GET /v1/repos/{repo_id}/portal/{asset_path}` (`HEAD`) | Validate optional `?branch=`/`?sha=` and stream static portal asset from the resolved branch/commit portal bundle with strict CSP/security and caching headers; `HEAD` short-circuits via storage `head_object` metadata (`ETag` + `Content-Length`) without streaming body |
| `GET /v1/portal/{ticket}` (`HEAD`) | Validate signed bearer ticket (no `Authorization` header required) and redirect (`302`) to `/v1/portal/{ticket}/` (`401` invalid/expired, `404` disabled) |
| `GET /v1/portal/{ticket}/{asset_path}` (`HEAD`) | Validate signed ticket and stream static portal asset pinned strictly to the ticket's `(repo_id, portal_prefix)` (ignoring query overrides) with strict CSP/security and caching headers; `HEAD` uses storage `head_object` metadata only; ticket path segment is redacted in `uvicorn.access` logs |
| `POST /v1/embed` | Proxy query/doc embedding batches (`256 KiB` cap, per-token rate limit) to `svc-embed` using `EMBED_INTERNAL_TOKEN` |

### Push Webhooks (`1 MiB` Cap)

| Method & Path | Description |
| :--- | :--- |
| `POST /webhooks/github` | Validate auth headers and repo slug before DB lookup (`401`), verify `X-Hub-Signature-256` HMAC using repo's `webhook_secret_env`, deduplicate delivery IDs via bounded TTL cache, ignore tags/deletes/untracked branches/already-indexed SHAs (`200`), and coalesce pushes matching `repo.tracked_branches` into `index_jobs` per `(repo_id, branch)` (`202`) |
| `POST /webhooks/gitlab` | Validate auth header and repo slug before DB lookup (`401`), verify `X-Gitlab-Token` constant-time match, deduplicate `X-Gitlab-Event-UUID` deliveries via bounded TTL cache, ignore tags/deletes/untracked branches/already-indexed SHAs (`200`), and coalesce pushes matching `repo.tracked_branches` into `index_jobs` per `(repo_id, branch)` (`202`) |

### Admin Endpoints (`admin` Role Only, Audited in `audit_events`)

| Method & Path | Description |
| :--- | :--- |
| `GET /v1/admin/overview` | Platform KPIs, settings, and live PostgreSQL + Storage + `svc-embed` health |
| `GET /v1/admin/repos` | Paginated, searchable repository catalog (`q`, `forge`, `enabled`, `limit`, `offset`) with `tracked_branches`, `branch_snapshots`, `active_job`, full per-repo `active_jobs`, and `auth_mode` / `credential_profile_id` summary |
| `POST /v1/admin/repos` | Register a single repository (HTTPS-only `clone_url`, `tracked_branches` names/globs, env-ref-only secret validation, optional `credential_profile_id` mutually exclusive with inline `token_env` / `github_app_*`, optional `portal_enabled` override) |
| `POST /v1/admin/repos/bulk` | Bulk upsert up to 500 repositories (omitting `tracked_branches` preserves existing patterns on update; explicit `[]` resets to `[default_branch]`; supports `credential_profile_id` or inline auth) with optional `trigger_rebuild` and `portal_enabled` override |
| `GET /v1/admin/repos/{repo_id}` | Fetch single repository detail, per-branch latest snapshots (including portal metadata), recent snapshots, active jobs, and `auth_mode` / `credential_profile_*` summary |
| `PATCH /v1/admin/repos/{repo_id}` | Update repository metadata, `tracked_branches` patterns, credential profile or inline auth refs, or per-repo indexing/portal overrides (`portal_enabled: true\|false\|null`) |
| `DELETE /v1/admin/repos/{repo_id}` | Remove repository (deletes `api_token_repos` grants via FK cascade and cleans `snapshots`, `index_jobs`, and `repo_poll_state` under `pg_advisory_xact_lock`) |
| `POST /v1/admin/repos/{repo_id}/rebuild` | Enqueue coalesced indexing job (`202 Accepted`; optional `{"branch": "...", "sha": "...", "priority": ...}` body) |
| `GET /v1/admin/credentials` | List reusable Forge credential profiles (`forge`, `auth_kind`, `limit`, `offset`) with `repos_count` and `discovery_sources_count` usage counts (never exposes secrets or PEMs) |
| `POST /v1/admin/credentials` | Create a reusable `pat` or `github_app` Forge credential profile (SSRF-validated `api_base_url`, env-var / secret-file ref validation, raw PEM rejection; `409` on duplicate name) |
| `GET /v1/admin/credentials/{credential_id}` | Fetch single Forge credential profile and usage counts |
| `PATCH /v1/admin/credentials/{credential_id}` | Update a credential profile name, auth kind, `api_base_url`, or secret refs (`forge` is immutable; supports explicit `null` clearing) |
| `DELETE /v1/admin/credentials/{credential_id}` | Delete an unreferenced credential profile (`409 Conflict` when still referenced by any repo or discovery source) |
| `GET /v1/admin/jobs` | List `index_jobs` filtered by `status`, `repo_id`, `limit`, `offset` |
| `GET /v1/admin/jobs/{job_id}` | Fetch single job details |
| `POST /v1/admin/jobs/{job_id}/retry` | Retry a `failed` or `cancelled` job via coalescing enqueue (`409` on active/succeeded jobs) |
| `POST /v1/admin/jobs/{job_id}/cancel` | Cancel a `queued` or `running` job |
| `GET /v1/admin/tokens` | SQL-paginated/filtered API token metadata (`status`, `q`, `limit`, `offset`; never returns hashes or plaintext) |
| `POST /v1/admin/tokens` | Mint `read` or `admin` token (`201`, `Cache-Control: no-store`, reveal-once `plaintext_token`; rejects `admin` + `selected_repos` with `400`) |
| `DELETE /v1/admin/tokens/{token_id}` | Immediately revoke a token |
| `GET /v1/admin/settings` | Read singleton `server_settings` (including global `portal_enabled` toggle) |
| `PUT /v1/admin/settings` | Update singleton `server_settings` (including global `portal_enabled` toggle) |
| `GET /v1/admin/discovery-sources` | List configured GitHub Org / GitLab Group auto-discovery sources (`forge`, `enabled`, `limit`, `offset`) with `auth_mode`, `credential_profile_name`, and `webhook_token_env` |
| `POST /v1/admin/discovery-sources` | Register a GitHub Org or GitLab Group discovery source (SSRF-validated `api_base_url`, `credential_profile_id` or inline `token_env`, optional least-privilege `webhook_token_env`, env-ref-only `webhook_secret_env`, ReDoS-checked `include_regex`/`exclude_regex`) |
| `GET /v1/admin/discovery-sources/{source_id}` | Fetch single discovery source configuration and last sync counters/status |
| `PATCH /v1/admin/discovery-sources/{source_id}` | Update discovery source filters, credential profile / env refs, `webhook_token_env`, webhook provisioning, schedule, or enabled flag (supports explicit `null` clearing) |
| `DELETE /v1/admin/discovery-sources/{source_id}` | Remove discovery source (`ON DELETE SET NULL` preserves previously discovered repositories and audit events) |
| `POST /v1/admin/discovery-sources/{source_id}/sync` | Queue an immediate on-demand discovery sync (`202 Accepted`) picked up by the leader `worker-indexer` |
| `GET /v1/admin/audit` | Query append-only `audit_events` (`actor`, `action`, `target_type`, `limit`, `offset`) |

### Probes & Telemetry (Unauthenticated)

- `GET /healthz` — always-`200` process liveness (zero DB dependency).
- `GET /readyz` — `200` when PostgreSQL 18 and `SnapshotStore` are healthy (even if optional `svc-embed` is degraded); `503` otherwise.
- `GET /metrics` — Prometheus text-format exposition.

---

## `svc-embed` Internal HTTP API (`CTR-SVC-EMBED`, `:8082`)

Built with **FastAPI**, **Pydantic v2**, and **`orjson`** (100% DB-free). Canonical OpenAPI 3.1 schema: `apps/svc-embed/openapi.yaml`.

| Method & Path | Auth | Description |
| :--- | :--- | :--- |
| `POST /v1/embed` | `Bearer ${EMBED_INTERNAL_TOKEN}` | Embed `1..16` texts (`<= 16384` chars each, `256 KiB` cap) via warm Harrier ONNX pool; returns `503` + `Retry-After` if disabled/overloaded, `504` on request timeout |
| `GET /healthz` | None | Process liveness (`200`) |
| `GET /readyz` | None | `200` if `EMBED_ENABLED=false` or `workers_ready >= 1`; `503` otherwise |
| `GET /metrics` | None | Prometheus metrics (requests, latency, queue depth, worker restarts, ready workers, `svc_embed_model_sync_status` `1=synced/disabled`, `0=awaiting_seed/retry`, `-1=integrity_error`) |

---

## `worker-indexer` Ops HTTP Server (`:8083`)

Built with **FastAPI**, **Pydantic v2**, and **`orjson`** (configured via Pydantic v2 `IndexerWorkerConfig`):

- `GET /healthz` — process liveness (`200`)
- `GET /readyz` — `200` when PostgreSQL 18 and `SnapshotStore` are healthy; `503` otherwise
- `GET /metrics` — Prometheus metrics (jobs claimed/succeeded/failed/retried, cluster queue depth `indexer_jobs_queued`, oldest runnable job age `indexer_oldest_queued_job_age_seconds`, stale repo count `indexer_repos_stale_total`, build duration histogram, incremental seed hits, poller runs, capped-branch drops `indexer_poller_branches_capped_total`, org/group discovery cycles/sources/repo mutations, orphan GC deletions)
