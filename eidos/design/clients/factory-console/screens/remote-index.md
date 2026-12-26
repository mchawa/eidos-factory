---
type: design/screen
id: SCR-REMOTE-INDEX
title: "Remote Index & Snapshot Management"
status: active
version: "0.1.0"
route: "/index"
states:
  - name: active
    description: "Multi-repository remote index dashboard displaying live index-service connectivity, embedding worker readiness, global snapshot/polling settings, registered repositories with latest commit SHA and snapshot health, one-click Sync Now and Rebuild Now controls, per-repo CRUD, and copyable developer CLI configuration snippets."
  - name: empty
    description: "Prompt guiding operators to add their first repository when no repositories are registered for remote indexing."
  - name: degraded
    description: "Displays PostgreSQL repository configuration with a warning banner when index-service is unreachable or embeddings are disabled/unavailable."
---
# Screen: Remote Index & Snapshot Management

Primary operator dashboard for **Remote Index Only** deployments (and accessible alongside full factory navigation in **Full Software Factory** mode). Backed by `GET /v1/remote-index`, `PUT /v1/remote-index/settings`, `POST /v1/remote-index/sync`, `POST /v1/remote-index/repos/{repo_id}/rebuild`, and `/v1/repos*`, and live-refreshed over `/api/events` on `remote_index_updated` SSE events.

## Core Capabilities
- **Global Index Settings & Manual Sync**: Configure `enable_embeddings`, default `history_depth`, `max_snapshots`, `poll_interval_seconds`, and `public_index_url`, plus a one-click **Sync Now** action pushing sanitized env-var-referenced configuration to DB-free `index-service` (`PUT /v1/admin/config`).
- **Multi-Repo Snapshot Table & Actions**: Add, edit, toggle (`index_enabled`), or remove repositories with per-repo `index_history_depth` and `index_max_snapshots` overrides, inspect latest snapshot commit SHA, byte sizes, embedding status, and build timestamps, and trigger **Rebuild Now** per repository.
- **Developer CLI Snippets**: Renders copyable `eidos/eidos.yaml` (`context.index.remote_url`, `context.index.repo_id`, and `context.semantic.remote_embed_docs: false`) configuration and `eidos index pull` commands authenticating via `EIDOS_INDEX_REMOTE_TOKEN` set to the read-only `INDEX_READ_TOKEN` (never exposing `FACTORY_API_TOKEN` or raw secret values).
