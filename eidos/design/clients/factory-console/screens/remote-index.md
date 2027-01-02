---
type: design/screen
id: SCR-REMOTE-INDEX
title: "Overview, Repositories & Snapshots"
status: active
version: "1.2.0"
route: "/"
states:
  - name: active
    description: "Displays overview KPI cards (repos, snapshots, active jobs, tokens, storage and embed health), searchable/paginated 100+ repository table with per-branch snapshots, per-branch Open Portal links, on-demand Portal History drawer, Add/Edit/Delete repository sheets supporting tracked_branches globs and 4-mode auth editing, Bulk JSON/YAML Import modal, default and per-branch Rebuild triggers, and copyable developer eidos/eidos.yaml snippets."
  - name: empty
    description: "Guides operators to register a first repository or bulk import a repository manifest."
  - name: degraded
    description: "Shows live storage or svc-embed degradation banners while retaining repository management controls."
---
# Screen: Overview, Repositories & Snapshots

Root operator dashboard (`/`) backed directly by `GET /v1/admin/overview`, `GET /v1/admin/credentials`, `GET/POST /v1/admin/repos`, `POST /v1/admin/repos/bulk`, `PATCH/DELETE /v1/admin/repos/{repo_id}`, `POST /v1/admin/repos/{repo_id}/rebuild`, and on-demand `GET /repos/:repoId/snapshots` (`GET /v1/repos/{repo_id}/snapshots`).

## Core Capabilities
- **Platform Overview & Health**: Displays repository counts, total snapshots, queued/running/failed job counts, active tokens, and live PostgreSQL, RustFS/S3, and `svc-embed` status.
- **100+ Repository Management, Multi-Branch Tracking & Bulk Import**: Supports search (`q`), forge/enabled filtering, pagination with out-of-range page recovery, single Add/Edit/Delete repository drawers (HTTPS-only `clone_url` for public hosts with private/local `http://` support matching backend rules, immutable `forge` disabled on edit, `tracked_branches` exact names or glob patterns, tri-state `portal_enabled` override, table badges for credential profile / inline GitHub App / PAT auth, and a 4-mode `RepoAuthMode` selector — None, matching-forge Credential Profile, Inline PAT `token_env`, or Inline GitHub App `github_app_*` with key env-vs-file XOR — clearing conflicting fields cleanly on save), and a **Bulk JSON/YAML Import** modal submitting up to 500 repos (including optional `tracked_branches`, `portal_enabled`, and `credential_profile_id`) to `POST /v1/admin/repos/bulk` while validating and preserving `credential_profile_id` and `github_app_*` credential references (rejecting raw PEM material and simultaneous `credential_profile_id` / `token_env` / GitHub App configs), syncing optional `trigger_rebuild`, and displaying structured HTTP 400 per-item `errors[]`.
- **Per-Branch Snapshots, Rebuild Now, Open Portal, Portal History & Developer Snippets**: Displays per-branch latest snapshots with independent per-branch rebuild triggers alongside default-branch `Rebuild Now` (per-row fetchers with in-flight disable), displays portal build status badges (`portal live`, `portal pending`, `portal paused` for disabled repositories, `portal off`, `portal warning`) and per-branch `portal_warning` messages using `has_portal` (falling back to `portal_prefix`), provides a one-click default **Open Portal** link (`/repos/:repoId/portal`), per-branch portal links on non-default branch rows (`/repos/:repoId/portal?branch=...&sha=...`), and an on-demand **Portal History** sheet (`History` button -> `/repos/:repoId/snapshots` with branch filter and `Portals only` toggle showing commit SHA, branch, `is_latest`, `built_at`, `schema_version`, embeddings badge, portal status, and commit-pinned Open Portal links without extra queries on `/` initial load). All three routes (`/repos/:repoId/portal`, `/repos/:repoId/snapshots`, and `/portal/:ticket/*`) reject non-GET/HEAD requests via `action()` and inside `loader()` with defensive `405` headers; `/portal/:ticket/*` additionally derives browser-matching TLS CSP origins via `CONSOLE_PUBLIC_ORIGIN` or opt-in `CONSOLE_TRUST_PROXY_HEADERS` proxy headers. Also renders copyable `eidos/eidos.yaml` (`context.index.remote_url`, `context.index.repo_id`, `context.index.auto_seed: true`, and `context.semantic.remote_embed_docs: false`), `EIDOS_INDEX_REMOTE_TOKEN` placeholder commands, and GitHub/GitLab webhook setup snippets without exposing any real secrets.
