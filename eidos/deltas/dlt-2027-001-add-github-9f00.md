---
type: delta/mutation
id: DLT-2027-001-ADD-GITHUB-9F00
title: Add GitHub Org and GitLab Group Auto-Discovery
status: applied
intent:
  kind: feature
  motivation: "Eliminate manual repository catalog drift across 100+ repositories by periodically discovering GitHub Organization and GitLab Group repositories under PostgreSQL leader election, auto-registering matching repos for initial snapshot builds, auto-disabling archived or deleted repos without losing audit history, optionally provisioning push webhooks, and exposing operator CRUD and Sync Now controls."
mutations:
  - operation: modify
    target: CNT-FACTORY-DB
    details: "Add shared discovery DTOs, DISCOVERY_LEADER_LOCK_KEY, safe-regex/org/topic/bounds validators, and discovery_source_to_record mapper in table-free factory_core.db."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-DISCOVERY-OWNERSHIP-AND-SYNC-TRIGGER"
      body:
        contains:
          - "DISCOVERY_LEADER_LOCK_KEY"
          - "DiscoverySourceRecord"
  - operation: modify
    target: CMP-DB-ENGINE
    details: "Extend CMP-DB-ENGINE Public Surface with discovery records, DISCOVERY_LEADER_LOCK_KEY, validators, and mapper."
    expect:
      body:
        contains:
          - "DISCOVERY_LEADER_LOCK_KEY"
          - "DiscoverySourceRecord"
          - "validate_safe_regex"
          - "discovery_source_to_record"
  - operation: modify
    target: CMP-API-INDEX-DB
    details: "Add DiscoverySource ORM table (discovery_sources), nullable Repo.discovery_source_id FK (ON DELETE SET NULL), and Alembic migration 0002_discovery_sources.py (6 owned tables)."
    expect:
      body:
        contains:
          - "DiscoverySource"
          - "discovery_sources"
          - "0002_discovery_sources.py"
  - operation: modify
    target: CMP-API-INDEX-REPOSITORY
    details: "Add discovery source CRUD and request_discovery_source_sync methods to ApiIndexRepository and PostgresApiIndexRepository."
    expect:
      body:
        contains:
          - "discovery_sources"
  - operation: modify
    target: CMP-API-INDEX-APP
    details: "Add DiscoverySourceCreateRequest, DiscoverySourceUpdateRequest, serialize_discovery_source, and /v1/admin/discovery-sources CRUD + sync routes."
    expect:
      body:
        contains:
          - "DiscoverySourceCreateRequest"
          - "DiscoverySourceUpdateRequest"
  - operation: modify
    target: CTR-API-INDEX
    details: "Bump CTR-API-INDEX to 1.1.0 documenting the 6 /v1/admin/discovery-sources endpoints."
    expect:
      frontmatter:
        version: "1.1.0"
      body:
        contains:
          - "/v1/admin/discovery-sources"
          - "/v1/admin/discovery-sources/{source_id}/sync"
  - operation: modify
    target: CMP-WORKER-INDEXER-DB
    details: "Add DISCOVERY_SOURCES_TABLE and AUDIT_EVENTS_TABLE Core descriptors, discovery_source_id on REPOS_TABLE, and discovery_sources in worker-indexer Alembic exclude_tables."
    expect:
      body:
        contains:
          - "DISCOVERY_SOURCES_TABLE"
          - "AUDIT_EVENTS_TABLE"
  - operation: modify
    target: CMP-WORKER-INDEXER-REPOSITORY
    details: "Add discovery source listing, sync status recording, atomic auto-register/update/disable, and audit event append methods."
    expect:
      body:
        contains:
          - "discovery"
  - operation: modify
    target: CMP-INDEXER-DAEMON
    details: "Add apps/worker-indexer/src/worker_indexer/services/discovery.py (ForgeDiscoveryClient, GitHubDiscoveryClient, GitLabDiscoveryClient, DiscoveryRunner) and wire into IndexerWorker, IndexerWorkerConfig, and IndexerMetrics."
    expect:
      body:
        contains:
          - "DiscoveryRunner"
          - "GitHubDiscoveryClient"
          - "GitLabDiscoveryClient"
  - operation: modify
    target: CNT-WORKER-INDEXER
    details: "Update CNT-WORKER-INDEXER Public Surface and boundary prose for leader-elected Org/Group auto-discovery."
    expect:
      body:
        contains:
          - "DiscoveryRunner"
          - "DiscoveryCycleResult"
  - operation: modify
    target: CAP-SNAPSHOT-DISTRIBUTION
    details: "Update INV-DB-API-INDEX-MIGRATIONS for the 6 api-index-owned tables including discovery_sources."
    expect:
      frontmatter:
        version: "1.1.0"
      body:
        contains:
          - "discovery_sources"
  - operation: modify
    target: CAP-DISTRIBUTED-INDEXING
    details: "Bump CAP-DISTRIBUTED-INDEXING to 1.1.0 and bind INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE."
    expect:
      frontmatter:
        version: "1.1.0"
        technical.invariants.id:
          - "INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE"
      body:
        contains:
          - "INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE"
  - operation: add
    target: INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE
    details: "Bind leader-elected pagination, ReDoS-safe filter checks, rate-limit backoff, webhook provisioning, auto-register, and safe auto-disable."
    expect:
      frontmatter:
        rule: "DISCOVERY_LEADER_LOCK_KEY"
        test_binding: "apps/worker-indexer/tests/test_discovery.py::test_discovery_pagination_filters_backoff_webhooks_and_leader_lock"
  - operation: modify
    target: CAP-OPERATOR-WEB-CONSOLE
    details: "Bump CAP-OPERATOR-WEB-CONSOLE to 1.1.0 and bind INV-API-DISCOVERY-SOURCES-CRUD-AND-GUARDS."
    expect:
      frontmatter:
        version: "1.1.0"
        technical.invariants.id:
          - "INV-API-DISCOVERY-SOURCES-CRUD-AND-GUARDS"
      body:
        contains:
          - "INV-API-DISCOVERY-SOURCES-CRUD-AND-GUARDS"
  - operation: add
    target: INV-API-DISCOVERY-SOURCES-CRUD-AND-GUARDS
    details: "Bind admin CRUD, secret-ref validation, ReDoS-safe regex rejection, audit logging, and 202 sync trigger."
    expect:
      frontmatter:
        rule: "All /v1/admin/discovery-sources endpoints must require admin role, store strictly uppercase env-var secret refs validated against denylist and ALLOWED_SECRET_ENVS, validate SSRF-hardened api_base_url and ReDoS-safe include/exclude regexes, reject duplicate (forge, org_or_group) with 409, preserve repos/snapshots/audit_events on delete, queue sync requests with 202, and record audit_events on every mutation."
        test_binding: "apps/api-index/tests/test_discovery_sources_api.py::test_discovery_sources_crud_validation_audit_and_sync"
  - operation: modify
    target: SCR-SERVER-SETTINGS
    details: "Bump SCR-SERVER-SETTINGS to 1.1.0 for Discovery Sources management tab on /settings."
    expect:
      frontmatter:
        version: "1.1.0"
      body:
        contains:
          - "Discovery Sources"
vcs:
  branch: feat/issue-3-org-group-autodiscovery
  base_commit: db145884925d3a95a7ad8b8773f9af3eb4b3dc4b
---
# SpecDelta: Add GitHub Org and GitLab Group Auto-Discovery

## Problem Statement
Operators manually managing 100+ repositories via the UI or bulk API suffer catalog drift as repositories are added, renamed, archived, or deleted. Add periodic GitHub Organization and GitLab Group auto-discovery with strict secret-env hygiene, ReDoS-safe filtering, leader-elected execution with rate-limit backoff, optional webhook provisioning, audit trails, and operator UI controls under `/settings`.

## Non-Goals
- GitHub App installation-token authentication (handled separately in Issue #4; auth stays cleanly focused on nullable `token_env` with an extensible `ForgeAuthHeaderProvider` hook).
- Changing `worker-indexer` owned table schema or `index_jobs.trigger_source` CHECK constraint (auto-discovered initial builds reuse `trigger_source="poll"` to keep `worker-indexer` migration `0001` untouched).
- Automatic deletion of repository rows or historical `snapshots` / `audit_events` (archived or removed upstream repos are soft-disabled via `enabled = false`).

## Proposed Specification Changes
- `CNT-FACTORY-DB` / `CMP-DB-ENGINE`: Add `DISCOVERY_LEADER_LOCK_KEY` (`-4540741`), `VALID_DISCOVERY_FORGES`, `DiscoveryForgeKind`, `DiscoverySourceRecord`, `DiscoverySourceUpsertInput`, `discovery_source_to_record`, `validate_discovery_forge`, `validate_org_or_group`, `validate_topic_filter`, `validate_discovery_bounds`, `validate_safe_regex`, `compile_safe_regex`, and optional `RepoRecord.discovery_source_id`.
- `CMP-API-INDEX-DB` / `CAP-SNAPSHOT-DISTRIBUTION`: Add `DiscoverySource` (`discovery_sources`), nullable `Repo.discovery_source_id` (`REFERENCES discovery_sources(id) ON DELETE SET NULL`), and `apps/api-index/alembic/migrations/versions/0002_discovery_sources.py` (`down_revision = "0001"`).
- `CMP-API-INDEX-REPOSITORY` / `CMP-API-INDEX-APP` / `CTR-API-INDEX`: Add 6 admin endpoints under `/v1/admin/discovery-sources` (CRUD + `POST /{source_id}/sync` setting `sync_requested_at = NOW()` and returning `202`), strict Pydantic schemas, OpenAPI 3.1 parity (`1.1.0`), and `audit_events` logging.
- `CMP-WORKER-INDEXER-DB` / `CMP-WORKER-INDEXER-REPOSITORY` / `CMP-INDEXER-DAEMON` / `CNT-WORKER-INDEXER` / `CAP-DISTRIBUTED-INDEXING`: Exclude `discovery_sources` from worker Alembic autogenerate, add `DISCOVERY_SOURCES_TABLE` and `AUDIT_EVENTS_TABLE` Core descriptors, add `discovery.py` with paginated GitHub/GitLab clients (same-origin Link check, `follow_redirects=False`, bounded concurrency, `Retry-After` / `X-RateLimit-Reset` exponential backoff, optional webhook verify/provision), wire `DiscoveryRunner` into `IndexerWorker`, and bind `INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE`.
- `CAP-OPERATOR-WEB-CONSOLE` / `SCR-SERVER-SETTINGS`: Add Discovery Sources tab/panel on `/settings` (`apps/web-console/app/routes/settings.tsx`, `api.server.ts`, `types.ts`, `validation.ts`) showing sync status, discovered/registered/disabled counts, CRUD controls, and a "Sync Now" button.

## Implementation Plan
1. **Shared core (`packages/factory-core/src/factory_core/db/{types,engine,__init__}.py`)**: Implement discovery DTOs, lock key, safe-regex scanner, org/group/topic/bounds validators, `discovery_source_to_record`, and `RepoRecord.discovery_source_id` (covered via `CNT-FACTORY-DB`, `CMP-DB-ENGINE`).
2. **api-index DB & migration (`apps/api-index/src/api_index/db/{models,__init__}.py`, `apps/api-index/alembic/migrations/versions/0002_discovery_sources.py`)**: Add `DiscoverySource`, `Repo.discovery_source_id`, and migration `0002` (covered via `CMP-API-INDEX-DB`).
3. **api-index repository, schemas, routes, OpenAPI (`apps/api-index/src/api_index/repositories/{protocol,postgres}.py`, `apps/api-index/src/api_index/api/{app,schemas,routes_admin}.py`, `apps/api-index/src/api_index/__init__.py`, `apps/api-index/openapi.yaml`)**: Add CRUD + `sync` endpoints, audit events, and OpenAPI 3.1 parity (covered via `CMP-API-INDEX-REPOSITORY`, `CMP-API-INDEX-APP`, `CTR-API-INDEX`).
4. **worker-indexer DB descriptors, env exclusions, repository & discovery service (`apps/worker-indexer/alembic/migrations/env.py`, `apps/worker-indexer/src/worker_indexer/db/{models,__init__}.py`, `repositories/{protocol,postgres}.py`, `config/settings.py`, `api/health.py`, `services/{discovery,worker}.py`, `__init__.py`, `config/.env.example`)**: Implement leader-elected paginated discovery, ReDoS-safe filtering, `eidos/` checks, safe auto-disable only on clean full syncs, webhook verify/provision, rate-limit backoff, and Prometheus metrics (covered via `CMP-WORKER-INDEXER-DB`, `CMP-WORKER-INDEXER-REPOSITORY`, `CMP-INDEXER-DAEMON`, `CNT-WORKER-INDEXER`).
5. **Operator UI (`apps/web-console/app/lib/{types,api.server,validation}.ts`, `apps/web-console/app/routes/settings.tsx`)**: Add Discovery Sources tab/section under `/settings` (covered via `SCR-SERVER-SETTINGS`, `CNT-WEB-CONSOLE` body-only/unchanged public surface).
6. **Tests & Specs**: Add `apps/api-index/tests/test_discovery_sources_api.py`, `apps/worker-indexer/tests/test_discovery.py`, update fakes/migration/OpenAPI/settings tests, update living specs, run pytest/ruff/ty/web-console checks, `eidos delta verify`, diff review, `eidos delta apply`, and `eidos drift --uncommitted --json`.
