---
type: design/screen
id: SCR-SERVER-SETTINGS
title: "Global Settings, Health & Audit Log"
status: active
version: "1.0.0"
route: "/settings"
states:
  - name: active
    description: "Renders global server_settings editor, live PostgreSQL, RustFS/S3, and svc-embed health panels, and paginated filterable audit_events table."
  - name: validation_error
    description: "Highlights out-of-range settings or invalid public_api_url inputs returned by PUT /v1/admin/settings."
---
# Screen: Global Settings, Health & Audit Log

Configuration and observability console (`/settings`) backed by `GET /v1/admin/settings`, `PUT /v1/admin/settings`, `GET /v1/admin/overview`, and `GET /v1/admin/audit`.

## Core Capabilities
- **Global Settings Form**: Configures `enable_embeddings`, `portal_enabled`, `default_history_depth`, `default_max_snapshots`, `default_poll_interval_seconds`, `public_api_url`, `default_rate_limit_rpm`, `presigned_redirect_enabled`, and `presigned_ttl_seconds`.
- **Service Health & Audit Trail**: Displays live RustFS/S3 storage backend health, `svc-embed` worker pool readiness (`workers_ready`/`workers_total`, `model_id`, `embedding_dim`), PostgreSQL health, and a filterable append-only `audit_events` log (`actor`, `action`, `target_type`).
