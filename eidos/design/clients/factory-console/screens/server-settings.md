---
type: design/screen
id: SCR-SERVER-SETTINGS
title: "Global Settings, Health & Audit Log"
status: active
version: "1.2.0"
route: "/settings"
states:
  - name: active
    description: "Renders global server_settings editor, live PostgreSQL, RustFS/S3, and svc-embed health panels, paginated filterable audit_events table, Credentials tab (?tab=credentials), and Discovery Sources tab (?tab=discovery)."
  - name: validation_error
    description: "Highlights out-of-range settings, invalid public_api_url, invalid credential profile refs (including 409 conflict on delete of an in-use profile), or invalid discovery source inputs returned by PUT /v1/admin/settings, /v1/admin/credentials*, POST /v1/admin/discovery-sources, or PATCH /v1/admin/discovery-sources/{source_id}."
---
# Screen: Global Settings, Health & Audit Log

Configuration and observability console (`/settings`) backed by `GET /v1/admin/settings`, `PUT /v1/admin/settings`, `GET /v1/admin/overview`, `GET /v1/admin/audit`, `/v1/admin/credentials*`, and `/v1/admin/discovery-sources*`.

## Core Capabilities
- **Global Settings Form**: Configures `enable_embeddings`, `portal_enabled`, `default_history_depth`, `default_max_snapshots`, `default_poll_interval_seconds`, `public_api_url`, `default_rate_limit_rpm`, `presigned_redirect_enabled`, and `presigned_ttl_seconds`.
- **Service Health & Audit Trail**: Displays live RustFS/S3 storage backend health, `svc-embed` worker pool readiness (`workers_ready`/`workers_total`, `model_id`, `embedding_dim`), PostgreSQL health, and a filterable append-only `audit_events` log (`actor`, `action`, `target_type`).
- **Credentials Tab (`?tab=credentials`)**: Manages reusable non-secret `ForgeCredentialRecord` profiles (`CredentialForge`, `CredentialAuthKind`, `CreateForgeCredentialInput`, `validateCredentialName`) supporting both PAT (`token_env`) and GitHub App (`github_app_id`, `github_app_installation_id`, key env-var or mounted secret-file ref, optional `api_base_url`), shows `repos_count` / `discovery_sources_count` usage badges, and surfaces `409 Conflict` feedback when deleting an in-use profile.
- **Discovery Sources Tab (`?tab=discovery`)**: Manages GitHub Organization and GitLab Group auto-discovery sources with `auth_mode` switching (None, matching-forge `credential_profile_id`, or inline `token_env`), optional least-privilege `webhook_token_env`, optional `http://`/`https://` `api_base_url`, topic/regex/`eidos/` filters, `default_index_enabled`, and webhook auto-provisioning toggle; displays `api_base_url`, profile/token auth badge, `webhook_secret_env`, `default_index_enabled`, `next_sync_at`, hover tooltips for truncated regexes, last sync status (`sync queued` prioritized over `paused`), and discovered/registered/disabled counts; exposes Add Source, Edit Source (including explicit clearing of nullable fields via `PATCH /v1/admin/discovery-sources/{source_id}`), Sync Now, Pause/Resume, and confirmed Delete controls with tab-scoped action feedback banners.
