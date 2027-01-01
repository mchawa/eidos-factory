---
type: design/screen
id: SCR-REMOTE-INDEX
title: "Overview, Repositories & Snapshots"
status: active
version: "1.0.0"
route: "/"
states:
  - name: active
    description: "Displays overview KPI cards (repos, snapshots, active jobs, tokens, storage and embed health), searchable/paginated 100+ repository table, Add/Edit/Delete repository sheets, Bulk JSON/YAML Import modal, Rebuild Now triggers, and copyable developer eidos/eidos.yaml snippets."
  - name: empty
    description: "Guides operators to register a first repository or bulk import a repository manifest."
  - name: degraded
    description: "Shows live storage or svc-embed degradation banners while retaining repository management controls."
---
# Screen: Overview, Repositories & Snapshots

Root operator dashboard (`/`) backed directly by `GET /v1/admin/overview`, `GET/POST /v1/admin/repos`, `POST /v1/admin/repos/bulk`, `PATCH/DELETE /v1/admin/repos/{repo_id}`, and `POST /v1/admin/repos/{repo_id}/rebuild`.

## Core Capabilities
- **Platform Overview & Health**: Displays repository counts, total snapshots, queued/running/failed job counts, active tokens, and live PostgreSQL, RustFS/S3, and `svc-embed` status.
- **100+ Repository Management & Bulk Import**: Supports search (`q`), forge/enabled filtering, pagination, single Add/Edit/Delete repository drawers (HTTPS-only `clone_url`, env-var secret refs only with control-plane denylist, tri-state `portal_enabled` override), and a **Bulk JSON/YAML Import** modal submitting up to 500 repos to `POST /v1/admin/repos/bulk` with optional `trigger_rebuild`.
- **Rebuild Now, Open Portal & Developer Snippets**: Triggers coalesced index rebuilds per repository, displays portal build status badges (`portal ready`, `portal pending`, `portal paused` for disabled repositories, `portal off`, `portal warning`) and `portal_warning` messages, provides a one-click **Open Portal** link (`/repos/:repoId/portal` -> cookie-free sandboxed `/portal/:ticket/`, both rejecting non-GET/HEAD via `action()` `405` and deriving browser-matching TLS CSP origins via `CONSOLE_PUBLIC_ORIGIN` or proxy headers) for repositories with published bundles, and renders copyable `eidos/eidos.yaml` (`context.index.remote_url`, `context.index.repo_id`, `context.semantic.remote_embed_url`, `context.semantic.remote_embed_docs: false`), `EIDOS_INDEX_REMOTE_TOKEN` placeholder commands, and GitHub/GitLab webhook setup snippets without exposing any real secrets.
