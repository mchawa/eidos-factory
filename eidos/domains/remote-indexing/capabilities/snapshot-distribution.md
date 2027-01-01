---
type: product/capability
id: CAP-SNAPSHOT-DISTRIBUTION
title: "Stateless Snapshot Distribution & Scoped Token Auth"
domain: DOM-REMOTE-INDEXING
status: active
version: "1.1.0"

business:
  personas:
    - eidos/personas/developer-client.md
    - eidos/personas/factory-operator.md
  policies:
    - eidos/policies/zero-llm-sdks.md

technical:
  containers:
    - "CNT-API-INDEX"
    - "CNT-FACTORY-STORAGE"
    - "CNT-FACTORY-SECURITY"
    - "CNT-FACTORY-DB"
  components:
    - "CMP-API-INDEX-APP"
    - "CMP-API-INDEX-AUTH"
    - "CMP-API-INDEX-WEBHOOKS"
    - "CMP-API-INDEX-DB"
    - "CMP-API-INDEX-REPOSITORY"
    - "CMP-SNAPSHOT-STORE"
    - "CMP-SECURITY-GUARDS"
    - "CMP-DB-ENGINE"
  contracts:
    - "CTR-API-INDEX"
  invariants:
    - id: INV-ARCH-NO-CROSS-SERVICE-IMPORTS
      rule: "Python services under apps/{api-index,svc-embed,worker-indexer}/ must never import sibling app packages or declare peer-service pyproject.toml dependencies; zero files under packages/factory-core/src/factory_core/ may import apps/* packages (retired cli.py absent), and svc_embed must depend only on plain eidos-factory-core (no [db] extra) and never import factory_core.db or SQL drivers."
      test_binding: "tests/test_no_cross_service_imports.py::test_no_cross_service_imports_or_peer_dependencies"
    - id: INV-AUTH-TOKEN-SCOPED-AND-HASHED
      rule: "DB-managed API tokens must be stored strictly as SHA-256 hex digests (never plaintext), verified in constant time with role (read|admin), scope (all_repos|selected_repos), admin/all_repos enforcement, expiration, revocation, debounced last_used_at tracking, bootstrap ADMIN_API_TOKEN support, and bounded per-token rate limiting."
      test_binding: "apps/api-index/tests/test_auth.py::test_token_hashing_scoping_expiry_revocation_and_rate_limit"
    - id: INV-STORAGE-S3-SIGV4-AND-PRESIGN
      rule: "S3SnapshotStore must sign path-style AWS SigV4 requests (including streaming x-amz-content-sha256 uploads) and presigned GET URLs deterministically for RustFS/S3/GCS/R2, return list_objects metadata, reject unsafe object key traversal, build content-addressed immutable keys, and round-trip identically with FilesystemSnapshotStore."
      test_binding: "packages/factory-core/tests/test_storage.py::test_s3_sigv4_signing_presign_and_store_roundtrip"
    - id: INV-SECURITY-SSRF-AND-SECRET-ENV-GUARD
      rule: "factory_core.security must enforce SSRF-hardened validate_clone_url (blocking file:// over HTTP plus cloud metadata/CGNAT/fec0::/10/mixed-Teredo/loopback vectors), validate_secret_env_ref (enforcing DEFAULT_FORBIDDEN_SECRET_ENVS and ALLOWED_SECRET_ENVS), branch/slug validators, and redact_secret scrubbing of raw and URL-encoded credentials."
      test_binding: "packages/factory-core/tests/test_security.py::test_ssrf_and_secret_env_guards"
    - id: INV-API-SNAPSHOT-READ-ONLY-SCOPED
      rule: "api-index must enforce repo-scoped token auth on GET /v1/repos and GET /v1/repos/{repo_id}/index-snapshot (rejecting out-of-scope repos with 403, missing/invalid tokens with 401, and write methods with 405), evaluate If-None-Match (304) prior to 302 presigned redirect, emit ETag and all 9 X-Eidos-* integrity/schema headers on 200/302/304, and run with zero git, eidos CLI, or ONNX."
      test_binding: "apps/api-index/tests/test_client_api.py::test_snapshot_scoped_auth_etag_headers_and_presign_redirect"
    - id: INV-API-PORTAL-SECURITY-ISOLATION
      rule: "api-index portal endpoints (/v1/repos/{repo_id}/portal*, /v1/portal/{ticket}*) must enforce repo authorization or constant-time HMAC-signed expiring tickets with live repo/portal_enabled revocation checks, reject raw/encoded path traversal (400) and disallowed MIME extensions (404), set private immutable Cache-Control on hashed assets and no-store on HTML/data, emit X-Content-Type-Options: nosniff, Referrer-Policy: no-referrer, HTML Content-Security-Policy starting with sandbox allow-scripts (never allow-same-origin, allow-forms, allow-top-navigation, or allow-popups), and strict sandbox CSP (no allow-scripts or allow-same-origin) plus X-Frame-Options: DENY on image/svg+xml."
      test_binding: "apps/api-index/tests/test_portal.py::test_portal_auth_traversal_headers_tickets_and_isolation"
    - id: INV-API-WEBHOOK-COALESCED-ENQUEUE
      rule: "POST /webhooks/github and POST /webhooks/gitlab on api-index must enforce 1 MiB body caps (413), enforce secret-env denylist and ALLOWED_SECRET_ENVS, authenticate forge signatures (401), ignore tags/deletions/non-default branches (200), and coalesce default-branch pushes into PostgreSQL index_jobs (202)."
      test_binding: "apps/api-index/tests/test_webhooks.py::test_github_and_gitlab_push_webhooks_verify_and_coalesce_jobs"
    - id: INV-DB-API-INDEX-MIGRATIONS
      rule: "apps/api-index/alembic/alembic.ini (script_location = %(here)s/migrations, version_table=alembic_version_api_index, python -m api_index.db.migrate, apps/api-index/scripts/{migrate.sh,makemigrations.sh}) must use autogenerated Alembic migrations with sibling exclude_tables filtering (zero raw .sql files), own strictly the 5 api-index tables (server_settings, repos, api_tokens, api_token_repos, audit_events) in parity with isolated API_INDEX_METADATA, and emit clean offline SQL."
      test_binding: "apps/api-index/tests/test_migrations.py::test_api_index_alembic_migrations_offline_sql_and_model_parity"
---
# Capability: Stateless Snapshot Distribution & Scoped Token Auth

## Job To Be Done (JTBD)
Allow [`PER-DEVELOPER-CLIENT`](../../../personas/developer-client.md) workstations and CI pipelines across 100+ repositories to pull verified, immutable compressed Eidos SQLite snapshots (`GET /v1/repos`, `GET /v1/repos/{repo_id}/index-snapshot`) through horizontally scalable, stateless `CNT-API-INDEX` pods backed by S3/RustFS (`CNT-FACTORY-STORAGE`), shared SSRF/secret-env guards (`CNT-FACTORY-SECURITY`), PostgreSQL-managed SHA-256 repo-scoped API tokens (`CMP-API-INDEX-AUTH`), and authenticated GitHub/GitLab push webhook ingestion (`CMP-API-INDEX-WEBHOOKS`).

## Active Invariants
- `INV-ARCH-NO-CROSS-SERVICE-IMPORTS`
- `INV-AUTH-TOKEN-SCOPED-AND-HASHED`
- `INV-STORAGE-S3-SIGV4-AND-PRESIGN`
- `INV-SECURITY-SSRF-AND-SECRET-ENV-GUARD`
- `INV-API-SNAPSHOT-READ-ONLY-SCOPED`
- `INV-API-PORTAL-SECURITY-ISOLATION`
- `INV-API-WEBHOOK-COALESCED-ENQUEUE`
- `INV-DB-API-INDEX-MIGRATIONS`
