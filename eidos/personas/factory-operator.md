---
type: product/persona
id: PER-FACTORY-OPERATOR
title: "Platform Operator & Administrator"
status: active
role_type: admin
---
# Persona: Platform Operator & Administrator

Operates the self-hosted `eidos-factory` remote index, static Eidos Portal, and embedding platform across 100+ repositories via the React Router v8 SSR Web Console (`apps/web-console`) and `/v1/admin/*` API. Registers and manages multi-branch repositories individually or via bulk JSON/YAML import, configures reusable Forge credential profiles (`forge_credentials`, PAT and GitHub App) and leader-elected GitHub Org / GitLab Group auto-discovery sources (`discovery_sources`), triggers and troubleshoots per-branch `index_jobs` rebuilds, launches and inspects sandboxed per-branch/historical Eidos Portals, provisions and revokes repo-scoped SHA-256 `api_tokens`, tunes global `server_settings`, monitors PostgreSQL 18, RustFS/S3, and `svc-embed` health, and reviews the append-only `audit_events` trail.
