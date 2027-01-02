# Operate the Web Console

The React Router v8 SSR Web Console (`apps/web-console`, port `3000`) talks directly to `api-index` `/v1/admin/*` and manages 100+ repositories, indexing jobs, repo-scoped API tokens, global settings, and audit logs.

## 1. Sign In (`/login`)

Navigate to `/login` and authenticate with either:

- The bootstrap `ADMIN_API_TOKEN` environment variable configured on `api-index`, or
- Any DB-managed `api_tokens` credential with `role = "admin"`.

`web-console` verifies the token server-side against `GET /v1/admin/overview` and seals an AEAD-encrypted (`HKDF-SHA256` + `AES-256-GCM`) `HttpOnly; SameSite=Strict` cookie. The raw admin token is never exposed to client-side JavaScript. Clicking **Sign out** sends a CSRF-safe `POST /logout` clearing the cookie immediately.

## 2. Onboard Repositories (`/`)

The root route `/` combines overview KPIs with the paginated, searchable repository catalog:

- **Single Repo Registration**: Click **Add Repository**, select the forge (`github`, `gitlab`, or `bare_git`), enter `owner/repo` slug (lowercase), default branch, comma-separated `tracked_branches` (exact branch names or case-sensitive globs such as `main, release/*`, auto-synced when editing a single-branch repo's default branch), optional custom HTTPS `clone_url`, optional `webhook_secret_env`, and choose an auth mode (**None**, **Credential Profile** matching the repo forge, **Inline PAT (`token_env`)**, or **Inline GitHub App** with `app_id`, `installation_id`, and env-var or secret-file key ref — raw credentials are never stored in PostgreSQL).
- **Bulk JSON/YAML Import (100+ Repos)**: Click **Bulk Import** and paste a JSON or YAML list (including inline `[...]` or multi-line YAML block lists for `tracked_branches`) of up to 500 repositories (with optional `trigger_rebuild: true` and `credential_profile_id`). Omitting `tracked_branches` preserves existing branch patterns on update; explicit `[]` resets to `[default_branch]`. The Console posts to `POST /v1/admin/repos/bulk` and reports created/updated counts and enqueued jobs.
- **Trigger Per-Branch Rebuilds & Monitor Active Jobs**: Click **Rebuild Now** for the default branch or the per-branch rebuild icon on any tracked branch row (`POST /v1/admin/repos/{repo_id}/rebuild` with optional `branch`). All concurrent queued/running branch jobs appear inline via `active_jobs`, disabling duplicate rebuild triggers per branch while active.
- **Per-Branch Portals & Portal History**: Click **Open Portal** for the default branch (`/repos/:repoId/portal`), the compact portal link next to any non-default branch snapshot row (`/repos/:repoId/portal?branch=...&sha=...`), or **History** to open the on-demand **Portal History** drawer (`/repos/:repoId/snapshots`) with branch filtering, a **Portals only** toggle, portal build status (`live`, `warning`, `none`), and commit-pinned portal launchers.
- **Developer Snippets**: Select any repository to copy ready-to-paste `eidos/eidos.yaml` client configuration and GitHub/GitLab webhook URLs.

## 3. Monitor Indexing Jobs (`/jobs`)

Inspect the durable PostgreSQL `index_jobs` queue across all 5 states (`queued`, `running`, `succeeded`, `failed`, `cancelled`):

- Filter by job status or repository ID and inspect each job's target `branch`.
- Inspect active worker ID, attempt counter, lease expiration, build duration, and redacted error messages.
- **Retry** failed or cancelled jobs (`POST /v1/admin/jobs/{job_id}/retry`, safely coalescing with any existing queued job for the same `(repo_id, branch)`).
- **Cancel** queued or running jobs (`POST /v1/admin/jobs/{job_id}/cancel`; fenced workers detect cancellation on their next lease heartbeat and abort cleanly).

## 4. Provision Scoped API Tokens (`/tokens`)

Issue least-privilege credentials instead of sharing `ADMIN_API_TOKEN`:

1. Click **Create Token** and choose:
   - **Role**: `read` (client snapshot pull + `/v1/embed`) or `admin` (full `/v1/admin/*` management, strictly `all_repos`).
   - **Scope**: `all_repos` or `selected_repos` (search and pick specific repositories for `read` tokens).
   - **Expiration & Rate Limit**: optional `expires_at` timestamp and per-token `rate_limit_rpm` override.
2. Copy the **reveal-once** `plaintext_token` (`eidos_rk_...` or `eidos_ak_...`) from the confirmation banner. PostgreSQL stores only its SHA-256 hex digest and short prefix.
3. Click **Revoke** to immediately invalidate leaked or expired credentials without restarting any service.

## 5. Tune Settings, Manage Credentials & Auto-Discovery, and Review Audit Trail (`/settings`)

- **Settings & Audit tab**:
  - Update singleton `server_settings`: `enable_embeddings`, `default_history_depth`, `default_max_snapshots`, `default_poll_interval_seconds`, `public_api_url`, `default_rate_limit_rpm`, `presigned_redirect_enabled`, and `presigned_ttl_seconds`.
  - Check live health cards for **PostgreSQL 18**, **RustFS / S3 Object Storage**, and **`svc-embed`** (ready workers, loaded model ID, and embedding dimension).
  - Filter the append-only `audit_events` log by actor, action, or target type.
- **Credentials tab** (`?tab=credentials`):
  - Create, edit, and delete reusable **Forge Credential Profiles** (`PAT` env-var ref or `GitHub App` `app_id`, `installation_id`, key env-var **or** secret-file ref, and optional `api_base_url`).
  - Inspect how many repositories and discovery sources currently reference each profile; deleting an in-use profile fails cleanly with `409 Conflict` until dependents are reassigned.
- **Discovery Sources tab** (`?tab=discovery`):
  - Click **Add Source** to register a GitHub Organization or GitLab Group (including nested subgroups and optional self-hosted `api_base_url`), choosing either a matching-forge **Credential Profile** (`credential_profile_id`, including GitHub App profiles for App-based Org auto-discovery) or an inline `token_env`, plus optional least-privilege `webhook_token_env`, `webhook_secret_env`, `eidos/` requirement, topic filter, ReDoS-validated `include_regex`/`exclude_regex`, default indexing toggle, optional webhook auto-provisioning, and periodic sync interval (`0` for manual-only or `60..86400`s).
  - Click the **Edit** button on any row to modify settings or clear optional fields (sending explicit `null`/`[]` values via `PATCH /v1/admin/discovery-sources/{source_id}`).
  - Click **Sync Now** (`POST /v1/admin/discovery-sources/{source_id}/sync`) to queue an immediate out-of-band discovery run, **Pause / Resume** to toggle periodic scheduling, or **Delete** (confirming via dialog; previously discovered repositories and audit history are preserved).
