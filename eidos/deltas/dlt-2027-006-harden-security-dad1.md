---
type: delta/mutation
id: DLT-2027-006-HARDEN-SECURITY-DAD1
title: "Harden security, reliability, and UX across core and all four services"
status: applied
intent:
  kind: enabler
  motivation: "Resolve all Wave 1 Critical, High, Medium, and Low security, reliability, contract, and UX findings from the deep review across factory-core, svc-embed, worker-indexer, api-index, and web-console."
vcs:
  branch: main
  base_commit: 26ffbe6d22912f2e07c28891d7cef085feeedf44
mutations:
  - operation: modify
    target: POL-SECURITY-SCOPE
    details: "Extend control-plane/cloud/proxy secret-env denylist prefixes and SSRF coverage (SIIT IPv6, metadata subdomains, broadcast)."
    expect:
      body:
        contains:
          - "AWS_*"
          - "::ffff:0:0:0/96"
  - operation: modify
    target: CAP-SNAPSHOT-DISTRIBUTION
    details: "Co-evolve snapshot distribution, portal security, webhook pre-auth, SSRF, and S3 invariants for Wave 1 hardening."
    expect:
      body:
        contains:
          - "INV-API-SNAPSHOT-READ-ONLY-SCOPED"
          - "INV-API-PORTAL-SECURITY-ISOLATION"
  - operation: modify
    target: CAP-DISTRIBUTED-INDEXING
    details: "Co-evolve worker indexing, immutable portal build/GC, mirror cache, GitHub App permission scoping, discovery, and worker migration 0004 invariants."
    expect:
      body:
        contains:
          - "INV-INDEXER-INCREMENTAL-ATOMIC-PUBLISH"
          - "INV-DB-WORKER-INDEXER-MIGRATIONS"
  - operation: modify
    target: CAP-WARM-EMBEDDING-POOL
    details: "Co-evolve svc-embed non-blocking startup, cgroup thread caps, single request deadline, embed proxy sanitization, and offline fail-closed model sync invariants."
    expect:
      body:
        contains:
          - "INV-EMBED-SVC-DB-FREE-AND-AUTH"
          - "INV-EMBED-POOL-ISOLATED-RECOVERY"
  - operation: modify
    target: CAP-OPERATOR-WEB-CONSOLE
    details: "Co-evolve Web Console CSRF, __Host- cookie, custom server.mjs redaction/security headers, and hardened worker/console Dockerfile invariants."
    expect:
      body:
        contains:
          - "INV-WEB-CONSOLE-SESSION-NO-TOKEN-LEAK"
          - "INV-DEPLOY-COMPOSE-KUSTOMIZE-ISOLATION"
  - operation: modify
    target: CTR-API-INDEX
    details: "Bump CTR-API-INDEX to 1.3.0 with Cache-Control: private + Vary: Authorization, 4 HEAD portal operations, uniform 401 webhooks, SQL-paginated admin lists, and full OpenAPI schema parity."
    expect:
      frontmatter:
        version: "1.3.0"
      body:
        contains:
          - "Cache-Control: private, max-age=31536000, immutable"
          - "Vary: Authorization"
          - "HEAD /v1/portal/{ticket}"
  - operation: modify
    target: CTR-SVC-EMBED
    details: "Document non-blocking Harrier background startup, bounded backoff retries, and EmbedRequest additionalProperties: false."
    expect:
      body:
        contains:
          - "additionalProperties: false"
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Publish DB pool sizing and libpq TCP keepalive constants on CNT-FACTORY-DB."
    expect:
      body:
        contains:
          - "DEFAULT_DB_POOL_SIZE"
          - "DEFAULT_PG_KEEPALIVE_CONNECT_ARGS"
  - operation: modify
    target: CMP-DB-ENGINE
    details: "Document configurable DB pools, port validation, keepalives, job branch/priority validation, and hardened validate_safe_regex."
    expect:
      body:
        contains:
          - "DEFAULT_DB_POOL_SIZE"
          - "DEFAULT_PG_KEEPALIVE_CONNECT_ARGS"
  - operation: modify
    target: CNT-FACTORY-OBSERVABILITY
    details: "Document cardinality-capped MetricsRegistry (DEFAULT_MAX_SERIES), locked render_lines, Histogram finiteness guard, and hardened JsonLogFormatter."
    expect:
      body:
        contains:
          - "DEFAULT_MAX_SERIES"
  - operation: modify
    target: CMP-OBSERVABILITY-METRICS
    details: "Update CMP-OBSERVABILITY-METRICS responsibility and public surface with DEFAULT_MAX_SERIES."
    expect:
      body:
        contains:
          - "DEFAULT_MAX_SERIES"
  - operation: modify
    target: CNT-FACTORY-SECURITY
    details: "Document SIIT IPv6, metadata subdomain, broadcast SSRF guards, expanded FORBIDDEN_SECRET_ENV_PREFIXES, ghr_/truncated-PEM redaction, and branch-glob public surface parity."
    expect:
      body:
        contains:
          - "::ffff:0:0:0/96"
          - "validate_tracked_branches"
  - operation: modify
    target: CMP-SECURITY-GUARDS
    details: "Update CMP-SECURITY-GUARDS for SIIT IPv6, metadata subdomains, broadcast, expanded secret-env prefixes, and ghr_/PEM redaction."
    expect:
      body:
        contains:
          - "AWS_"
          - "::ffff:0:0:0/96"
  - operation: modify
    target: CNT-FACTORY-STORAGE
    details: "Record DEC-STORAGE-IMMUTABLE-PORTAL-PREFIXES and publish validate_portal_prefix plus S3 retry/multipart/list-bound defaults."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-STORAGE-IMMUTABLE-PORTAL-PREFIXES"
      body:
        contains:
          - "validate_portal_prefix"
          - "DEFAULT_S3_MULTIPART_THRESHOLD_BYTES"
  - operation: modify
    target: CMP-SNAPSHOT-STORE
    details: "Document region-aware ensure_bucket, S3 retries/multipart/async I/O/session token, RFC 3986 SigV4, trailing-'/' sync_prefix_to_dir, and validate_portal_prefix."
    expect:
      body:
        contains:
          - "validate_portal_prefix"
          - "DEFAULT_S3_TIMEOUT_SECONDS"
  - operation: modify
    target: CNT-SVC-EMBED
    details: "Record DEC-SVC-EMBED-ASYNC-STARTUP-AND-CGROUP-THREADS for non-blocking Harrier startup and cgroup CPU thread caps."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SVC-EMBED-ASYNC-STARTUP-AND-CGROUP-THREADS"
      body:
        contains:
          - "inter_op_num_threads=1"
  - operation: modify
    target: CMP-EMBED-POOL
    details: "Publish cgroup CPU thread resolvers and retry/seed-wait constants; document single request deadline, dead-on-boot recovery, empty-token/<f4 guards, and fail-closed offline sync."
    expect:
      body:
        contains:
          - "detect_available_cpus"
          - "resolve_onnx_intra_op_threads"
  - operation: modify
    target: CMP-SVC-EMBED-APP
    details: "Document supervised background Harrier startup task, bounded exponential backoff + jitter retries, and strict EmbedRequest payload validation."
    expect:
      body:
        contains:
          - "DEFAULT_MODEL_SYNC_RETRY_MAX_SECONDS"
  - operation: modify
    target: CNT-WORKER-INDEXER
    details: "Record DEC-INDEXER-GRACE-AGED-S3-DELETION and document C1/H6-H13/M9-M16/worker-low hardening."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-INDEXER-GRACE-AGED-S3-DELETION"
      body:
        contains:
          - "ORPHAN_GC_LEADER_LOCK_KEY"
  - operation: modify
    target: CMP-INDEXER-DAEMON
    details: "Document graceful SIGTERM lease release, immediate cancelled transition, poll_interval<=0 SQL filter, discovery error backoff/branch rename/secondary rate-limit abort, and DEFAULT_SHUTDOWN_GRACE_SECONDS."
    expect:
      body:
        contains:
          - "DEFAULT_SHUTDOWN_GRACE_SECONDS"
  - operation: modify
    target: CMP-INDEXER-PIPELINE
    details: "Document C1 symlink/sidecar sanitization, PRAGMA quick_check, atomic mirror staging/quarantine/per-repo locks/per-job refs, immutable portal prefixes, dedicated ORPHAN_GC_LEADER_LOCK_KEY, permission-scoped GitHub App tokens, and DNS SSRF transport."
    expect:
      body:
        contains:
          - "ORPHAN_GC_LEADER_LOCK_KEY"
          - "delete_pruned_snapshot_keys"
          - "GITHUB_APP_PERMISSIONS_READ"
          - "validate_resolved_url_ips"
  - operation: modify
    target: CMP-WORKER-INDEXER-DB
    details: "Document Alembic migration 0004_optimize_index_jobs_indexes.py (idx_index_jobs_snapshot_id and partial idx_index_jobs_claim)."
    expect:
      body:
        contains:
          - "0004_optimize_index_jobs_indexes.py"
          - "idx_index_jobs_snapshot_id"
  - operation: modify
    target: CMP-WORKER-INDEXER-REPOSITORY
    details: "Document to_regclass health check, cancel_running_job, release_job_lease, poll_interval_seconds<=0 SQL exclusion, and default-branch rename migration."
    expect:
      body:
        contains:
          - "cancel_running_job"
          - "release_job_lease"
  - operation: modify
    target: CNT-API-INDEX
    details: "Record DEC-API-INDEX-PRIVATE-SNAPSHOT-CACHING and publish PortalTicketConfigurationError and webhook dedup/pre-auth helpers."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-API-INDEX-PRIVATE-SNAPSHOT-CACHING"
      body:
        contains:
          - "PortalTicketConfigurationError"
          - "WebhookDeliveryCache"
  - operation: modify
    target: CMP-API-INDEX-APP
    details: "Document method allowlist metrics, private snapshot caching, untruncated branch_snapshots, SQL-paginated admin lists, transactional mutations, API_INDEX_TRUST_PROXY_HEADERS, fail-closed portal signer, NUL rejection, and sanitized embed proxy errors."
    expect:
      body:
        contains:
          - "PortalTicketConfigurationError"
          - "API_INDEX_TRUST_PROXY_HEADERS"
  - operation: modify
    target: CMP-API-INDEX-AUTH
    details: "Document AuthenticatedPrincipal.expires_at propagation for portal ticket expiry clamping."
    expect:
      body:
        contains:
          - "expires_at"
  - operation: modify
    target: CMP-API-INDEX-REPOSITORY
    details: "Document to_regclass health check, atomic transaction(), full SQL list/count pushdown, 42P01 savepoints, sorted bulk_upsert_repos, and narrowed IntegrityError handling."
    expect:
      body:
        contains:
          - "get_repo_slugs_by_ids"
          - "count_forge_credentials"
  - operation: modify
    target: CMP-API-INDEX-WEBHOOKS
    details: "Document pre-auth validate_webhook_auth_headers, repo slug validation, and bounded TTL WebhookDeliveryCache."
    expect:
      body:
        contains:
          - "WebhookDeliveryCache"
          - "validate_webhook_auth_headers"
  - operation: modify
    target: CNT-WEB-CONSOLE
    details: "Record DEC-WEB-CONSOLE-CUSTOM-SERVER-PORTAL-REDACTION, expand source_path to include server.mjs/server.d.mts, and publish CSRF/cookie/error-boundary/proxy-trust exports."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-WEB-CONSOLE-CUSTOM-SERVER-PORTAL-REDACTION"
      body:
        contains:
          - "assertSameOriginMutation"
          - "HOST_SESSION_COOKIE_NAME"
          - "ConsoleRouteErrorBoundary"
  - operation: modify
    target: SCR-API-TOKENS
    details: "Document paginated/filtered /tokens view, server-backed searchable repo selector, per-row revoke, and explicit Cache-Control: no-store on reveal-once."
    expect:
      body:
        contains:
          - "Cache-Control: no-store"
  - operation: modify
    target: SCR-REMOTE-INDEX
    details: "Document Bulk Import HTTP 400 per-item errors, immutable forge on edit, out-of-range page recovery, opt-in CONSOLE_TRUST_PROXY_HEADERS, and auto_seed eidos.yaml snippet."
    expect:
      body:
        contains:
          - "CONSOLE_TRUST_PROXY_HEADERS"
          - "auto_seed: true"
---
# SpecDelta: Harden security, reliability, and UX across core and all four services

## Problem Statement
The post-baseline deep review (`HEAD fa87e4b`) identified Critical, High, Medium, and Low security, reliability, cross-service, contract, and UX defects across `packages/factory-core`, `apps/svc-embed`, `apps/worker-indexer`, `apps/api-index`, and `apps/web-console`. Wave 1 addresses all in-scope application/core findings while co-evolving affected Eidos contracts, containers, components, capabilities, policies, screens, decisions, and root tests.

## Proposed Specification Changes
- **Security & Trust Boundaries (`POL-SECURITY-SCOPE`, `CNT-FACTORY-SECURITY`, `CMP-SECURITY-GUARDS`, `CNT-WEB-CONSOLE`, `CNT-API-INDEX`)**: Block RFC 2765 SIIT IPv6, cloud metadata subdomains, and IPv4 broadcast; expand `FORBIDDEN_SECRET_ENV_PREFIXES` (mirrored in `apps/web-console/app/lib/validation.ts`); harden `validate_safe_regex`; scrub `ghr_` and truncated PEM headers; harden worker symlink/`-wal` handling and root-owned `/app` + `/opt/eidos`; enforce pre-auth webhook validation with uniform `401`; emit `Cache-Control: private` + `Vary: Authorization`; clamp portal ticket `exp` and fail closed `503` when signing secrets are unset; gate `X-Forwarded-*` trust behind `API_INDEX_TRUST_PROXY_HEADERS` / `CONSOLE_TRUST_PROXY_HEADERS`; replace `react-router-serve` with `apps/web-console/server.mjs` redacting `/portal/<ticket>` logs and setting global security + `no-store` headers; enforce same-origin CSRF checks, `__Host-` session cookies, and first-match-wins cookie parsing.
- **Reliability & Cross-Service Seams (`CNT-FACTORY-STORAGE`, `CNT-FACTORY-DB`, `CNT-FACTORY-OBSERVABILITY`, `CNT-SVC-EMBED`, `CNT-WORKER-INDEXER`, `CNT-API-INDEX`)**: Region-aware `ensure_bucket`, S3 retries/multipart/async I/O/`S3_SESSION_TOKEN`, RFC 3986 SigV4, trailing-`/` `sync_prefix_to_dir`, immutable `portals/repo-{id}/{sha}-{build_id}` prefixes (`DEC-STORAGE-IMMUTABLE-PORTAL-PREFIXES`); configurable DB pool + libpq keepalives + `to_regclass` `/readyz`; cardinality-capped `MetricsRegistry` + method allowlist; non-blocking Harrier startup + cgroup CPU thread caps + single request deadline + dead-on-boot recovery + fail-closed offline model sync (`DEC-SVC-EMBED-ASYNC-STARTUP-AND-CGROUP-THREADS`); `PRAGMA quick_check`, atomic mirror init/quarantine, per-repo locks + per-job scratch refs, graceful `SIGTERM` lease release, dedicated `ORPHAN_GC_LEADER_LOCK_KEY`, grace-aged S3 deletion (`DEC-INDEXER-GRACE-AGED-S3-DELETION`), worker Alembic migration `0004`, discovery error backoff + default-branch rename + secondary rate-limit abort + permission-scoped GitHub App tokens; SQL-paginated admin lists across all 6 endpoints, transactional admin mutations, and `CTR-API-INDEX` `1.3.0` OpenAPI parity.
- **Operator Web Console UX (`CNT-WEB-CONSOLE`, `SCR-API-TOKENS`, `SCR-REMOTE-INDEX`)**: Bulk Import HTTP 400 per-item errors, paginated/filtered `/tokens` and searchable repo selector, `ConsoleRouteErrorBoundary` shell retention on child `503`s, per-row fetchers with in-flight disabling, out-of-range page recovery, `ApiIndexClient` body-read `503` mapping, WCAG 2.2 fixes, and offline-friendly system fonts.

## Implementation Plan
1. **`packages/factory-core/**` (`CNT-FACTORY-SECURITY`, `CMP-SECURITY-GUARDS`, `CNT-FACTORY-STORAGE`, `CMP-SNAPSHOT-STORE`, `CNT-FACTORY-DB`, `CMP-DB-ENGINE`, `CNT-FACTORY-OBSERVABILITY`, `CMP-OBSERVABILITY-METRICS`)**: Implement M10, M17–M21, M24–M25, H2, H18, L-API-5..9, L-WORKER-5, L-INF-5 with `>= 90%` unit test coverage.
2. **`apps/svc-embed/**` (`CNT-SVC-EMBED`, `CMP-EMBED-POOL`, `CMP-SVC-EMBED-APP`, `CTR-SVC-EMBED`, `CAP-WARM-EMBEDDING-POOL`)**: Implement C3, H4 backoff, H5, M22–M23, L-EMB-1..4, L-INF-5 (`apps/svc-embed/src/svc_embed/api/{app,schemas}.py`, `config/settings.py`, `services/{harrier,pool,model_sync,model_seed}.py`, `openapi.yaml`).
3. **`apps/worker-indexer/**` (`CNT-WORKER-INDEXER`, `CMP-INDEXER-DAEMON`, `CMP-INDEXER-PIPELINE`, `CMP-WORKER-INDEXER-DB`, `CMP-WORKER-INDEXER-REPOSITORY`, `CAP-DISTRIBUTED-INDEXING`)**: Implement C1 (incl. root-owned `/app` + `/opt/eidos` in `apps/worker-indexer/Dockerfile`), H6–H10, H12–H13, H17, M9–M16, M38, L-WORKER-1..6, L-INF-3, and migration `0004_optimize_index_jobs_indexes.py`.
4. **`apps/api-index/**` (`CNT-API-INDEX`, `CMP-API-INDEX-APP`, `CMP-API-INDEX-AUTH`, `CMP-API-INDEX-REPOSITORY`, `CMP-API-INDEX-WEBHOOKS`, `CTR-API-INDEX`, `CAP-SNAPSHOT-DISTRIBUTION`)**: Implement H1–H3, H17–H18, M1–M8, M10, M37–M38, L-API-1..4, L-INF-3 and bump `apps/api-index/openapi.yaml` to `1.3.0` (`CMP-API-INDEX-DB` unchanged; covered via parent `CNT-API-INDEX`).
5. **`apps/web-console/**` (`CNT-WEB-CONSOLE`, `CAP-OPERATOR-WEB-CONSOLE`, `SCR-API-TOKENS`, `SCR-REMOTE-INDEX`)**: Implement H14–H16 (`server.mjs`, `server.d.mts`, `app/entry.server.tsx`, `Dockerfile`, `package.json`), M8, M20 mirror, M26–M33, L-WEB-1..9 (`CLT-FACTORY-CONSOLE`, `SCR-JOBS-QUEUE`, `SCR-LOGIN`, `SCR-SERVER-SETTINGS` body/UX behavior unchanged; covered via `CNT-WEB-CONSOLE`).
6. **Root Tests & Verification (`tests/test_deploy_manifests.py`, `tests/test_security_scope.py`, `eidos/**`)**: Update root Dockerfile & security-scope invariant assertions, run full `ruff`/`ty`/`pytest --cov`/`pnpm`/`eidos validate`/`eidos delta verify`/`eidos drift --strict --fail-on-warnings`, await `@wave1-verifier` approval, then run `eidos delta apply` and final post-apply `eidos drift`.
