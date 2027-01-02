---
type: product/capability
id: CAP-SNAPSHOT-DISTRIBUTION
title: "Stateless Snapshot Distribution & Scoped Token Auth"
domain: DOM-REMOTE-INDEXING
status: active
version: "1.2.1"

business:
  personas:
    - eidos/personas/developer-client.md
    - eidos/personas/factory-operator.md
  policies:
    - eidos/policies/zero-llm-sdks.md
    - eidos/policies/security-scope.md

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
      rule: "Python services under apps/{api-index,svc-embed,worker-indexer}/ (including src/ and alembic/migrations/) must never import sibling app packages or declare peer-service pyproject.toml dependencies; zero files under packages/factory-core/src/factory_core/ may import apps/* packages (retired cli.py absent), and svc_embed must depend only on plain eidos-factory-core (never eidos-factory-core[db] or SQL drivers) and never import factory_core.db or SQL drivers."
      test_binding: "tests/test_no_cross_service_imports.py::test_no_cross_service_imports_or_peer_dependencies"
    - id: INV-AUTH-TOKEN-SCOPED-AND-HASHED
      rule: "DB-managed API tokens must be stored strictly as SHA-256 hex digests (never plaintext), verified in constant time with role (read|admin), scope (all_repos|selected_repos), admin/all_repos enforcement, expiration, revocation, debounced last_used_at tracking, bootstrap ADMIN_API_TOKEN support, and bounded per-token rate limiting."
      test_binding: "apps/api-index/tests/test_auth.py::test_token_hashing_scoping_expiry_revocation_and_rate_limit"
    - id: INV-STORAGE-S3-SIGV4-AND-PRESIGN
      rule: "S3SnapshotStore must sign path-style AWS SigV4 requests (RFC 3986 query parsing, merged mixed-case headers, forced path-style for IPv6 literals, streaming x-amz-content-sha256 / multipart uploads, retries, region-aware ensure_bucket honoring S3_AUTO_CREATE_BUCKET and SKIP_BUCKET_ENSURE) and presigned GET URLs deterministically for RustFS/S3/GCS/R2, return bounded list_objects metadata, isolate trailing-'/' sync_prefix_to_dir prefixes, reject unsafe object key traversal, build content-addressed immutable snapshot and portal keys (using single-segment self-describing {slug_part}--{id} repo segments via repo_object_segment and accepting both self-describing and legacy portals/repo-{id}/{sha}[-{build_id}] via validate_portal_prefix), and round-trip identically with FilesystemSnapshotStore."
      test_binding: "packages/factory-core/tests/test_storage.py::test_s3_sigv4_signing_presign_and_store_roundtrip"
    - id: INV-SECURITY-SSRF-AND-SECRET-ENV-GUARD
      rule: "factory_core.security must enforce SSRF-hardened validate_clone_url (blocking file:// over HTTP plus cloud metadata hosts/subdomains, RFC 2765 SIIT ::ffff:0:0:0/96, IPv4 broadcast 255.255.255.255, CGNAT/fec0::/10/mixed-Teredo/loopback vectors), validate_secret_env_ref (enforcing DEFAULT_FORBIDDEN_SECRET_ENVS, expanded FORBIDDEN_SECRET_ENV_PREFIXES, and ALLOWED_SECRET_ENVS), branch/slug validators, and redact_secret/redact_secrets scrubbing of raw/URL-encoded credentials, ghr_ tokens, and truncated PEM headers."
      test_binding: "packages/factory-core/tests/test_security.py::test_ssrf_and_secret_env_guards"
    - id: INV-SECURITY-BRANCH-PATTERN-GLOB
      rule: "factory_core.security branch pattern helpers (validate_branch_pattern, validate_tracked_branches, match_branch_pattern, match_tracked_branches) must enforce Git ref safety and MAX_TRACKED_BRANCHES bounds, default empty/None patterns to [default_branch], and match strictly case-sensitive, slash-boundary-aware (* single segment, ** multi-segment with trailing prefix/** requiring >=1 segment, ? single non-slash char), literal-escaped, ReDoS-safe patterns."
      test_binding: "packages/factory-core/tests/test_security.py::test_branch_pattern_validation_and_glob_matching"
    - id: INV-API-SNAPSHOT-READ-ONLY-SCOPED
      rule: "api-index must enforce repo-scoped token auth on GET /v1/repos (returning tracked_branches, untruncated per-branch branch_snapshots, and bounded newest-first available_snapshots strictly for authorized enabled repos) and GET /v1/repos/{repo_id}/index-snapshot (optional ?branch=<name> defaulting to repo.default_branch when omitted/blank, rejecting out-of-scope repos with 403 without leaking available_snapshots, missing/invalid tokens with 401, and write methods with 405), emit Cache-Control: no-store on snapshot-miss 404 (filtering available_snapshots by requested branch/schema_version and omitting them on missing/disabled repos), evaluate If-None-Match (304) prior to 302 presigned redirect, emit Cache-Control: private, max-age=31536000, immutable on pinned-SHA 200 responses with Vary: Authorization across 200/302/304, emit ETag and all 10 X-Eidos-* integrity/branch/schema headers on 200/302/304, and run with zero git, eidos CLI, or ONNX."
      test_binding: "apps/api-index/tests/test_client_api.py::test_snapshot_scoped_auth_etag_headers_and_presign_redirect"
    - id: INV-API-PORTAL-SECURITY-ISOLATION
      rule: "api-index portal endpoints (/v1/repos/{repo_id}/portal*, /v1/portal/{ticket}*) must enforce repo authorization or constant-time HMAC-signed expiring tickets (clamping exp to issuing token expires_at, failing closed 503 when signing secrets are unset, validating self-describing portals/{slug_part}--{id}/{sha}[-{build_id}] and legacy portals/repo-{id}/{sha}[-{build_id}] prefixes) with live repo/portal_enabled revocation checks, reject raw/encoded path traversal (400) and disallowed MIME extensions (404), set private immutable Cache-Control on hashed assets and no-store on HTML/data, emit X-Content-Type-Options: nosniff, Referrer-Policy: no-referrer, HTML Content-Security-Policy starting with sandbox allow-scripts (never allow-same-origin, allow-forms, allow-top-navigation, or allow-popups, trusting X-Forwarded-* only when API_INDEX_TRUST_PROXY_HEADERS=true), and strict sandbox CSP (no allow-scripts or allow-same-origin) plus X-Frame-Options: DENY on image/svg+xml."
      test_binding: "apps/api-index/tests/test_portal.py::test_portal_auth_traversal_headers_tickets_and_isolation"
    - id: INV-API-PORTAL-BRANCH-HISTORY-PINNING
      rule: "POST /v1/repos/{repo_id}/portal/ticket and GET /v1/repos/{repo_id}/portal* must validate optional branch and sha ('latest' or hex), default omitted/latest branch strictly to repo.default_branch and prefer default_branch on pinned-SHA ties when branch is omitted, preserve validated query params on trailing-slash 302 redirects, pin minted tickets strictly to their signed (repo_id, portal_prefix, commit_sha, expires_at) ignoring query overrides and blocking cross-branch/commit access, and GET /v1/repos/{repo_id}/snapshots must enforce repo scope before lookup (403), support branch/has_portal/limit(1..100) filtering newest-first with Cache-Control: no-store, and omit portal_prefix and object-storage keys."
      test_binding: "apps/api-index/tests/test_portal.py::test_portal_branch_history_and_ticket_pinning_isolation"
    - id: INV-API-WEBHOOK-COALESCED-ENQUEUE
      rule: "POST /webhooks/github and POST /webhooks/gitlab on api-index must enforce 1 MiB body caps (413), reject missing/malformed auth headers and invalid repo slugs before DB lookup with uniform 401, enforce secret-env denylist and ALLOWED_SECRET_ENVS, authenticate forge signatures (401), deduplicate delivery IDs post-auth via bounded TTL cache, ignore tags/deletions/untracked branches/already-indexed SHAs (200), and coalesce pushes matching repo.tracked_branches into PostgreSQL index_jobs per (repo_id, branch) (202)."
      test_binding: "apps/api-index/tests/test_webhooks.py::test_github_and_gitlab_push_webhooks_verify_and_coalesce_jobs"
    - id: INV-DB-API-INDEX-MIGRATIONS
      rule: "apps/api-index/alembic/alembic.ini (script_location = %(here)s/migrations, version_table=alembic_version_api_index, python -m api_index.db.migrate, apps/api-index/scripts/{migrate.sh,makemigrations.sh}) must use autogenerated Alembic migrations (0001_initial.py, 0002_add_github_app_auth.py, 0003_add_repo_tracked_branches.py, 0004_add_portal_enabled.py, 0005_discovery_sources.py, 0006_forge_credentials.py) with sibling exclude_tables filtering (zero raw .sql files), own strictly the 7 api-index tables (server_settings including portal_enabled, forge_credentials, repos including JSONB tracked_branches, github_app_* columns, nullable portal_enabled, nullable discovery_source_id FK, and nullable credential_profile_id RESTRICT FK, discovery_sources including nullable credential_profile_id RESTRICT FK and webhook_token_env, api_tokens, api_token_repos, audit_events) in parity with isolated API_INDEX_METADATA, and emit clean offline SQL."
      test_binding: "apps/api-index/tests/test_migrations.py::test_api_index_alembic_migrations_offline_sql_and_model_parity"
---
# Capability: Stateless Snapshot Distribution & Scoped Token Auth

## Job To Be Done (JTBD)
Allow [`PER-DEVELOPER-CLIENT`](../../../personas/developer-client.md) workstations and CI pipelines across 100+ repositories to pull verified, immutable compressed Eidos SQLite snapshots (`GET /v1/repos`, `GET /v1/repos/{repo_id}/index-snapshot?branch=...`) across `tracked_branches` through horizontally scalable, stateless `CNT-API-INDEX` pods backed by S3/RustFS (`CNT-FACTORY-STORAGE`), shared SSRF/secret-env/branch-glob guards (`CNT-FACTORY-SECURITY`), PostgreSQL-managed SHA-256 repo-scoped API tokens (`CMP-API-INDEX-AUTH`), `discovery_sources` admin configuration, and authenticated GitHub/GitLab push webhook ingestion (`CMP-API-INDEX-WEBHOOKS`).

## Active Invariants
- `INV-ARCH-NO-CROSS-SERVICE-IMPORTS`
- `INV-AUTH-TOKEN-SCOPED-AND-HASHED`
- `INV-STORAGE-S3-SIGV4-AND-PRESIGN`
- `INV-SECURITY-SSRF-AND-SECRET-ENV-GUARD`
- `INV-SECURITY-BRANCH-PATTERN-GLOB`
- `INV-API-SNAPSHOT-READ-ONLY-SCOPED`
- `INV-API-PORTAL-SECURITY-ISOLATION`
- `INV-API-PORTAL-BRANCH-HISTORY-PINNING`
- `INV-API-WEBHOOK-COALESCED-ENQUEUE`
- `INV-DB-API-INDEX-MIGRATIONS`
