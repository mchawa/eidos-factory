---
type: product/capability
id: CAP-DISTRIBUTED-INDEXING
title: "Distributed PG Job Queue, Incremental Indexer & Poller"
domain: DOM-REMOTE-INDEXING
status: active
version: "1.2.1"

business:
  personas:
    - eidos/personas/factory-operator.md
    - eidos/personas/developer-client.md
  policies:
    - eidos/policies/zero-llm-sdks.md
    - eidos/policies/security-scope.md

technical:
  containers:
    - "CNT-WORKER-INDEXER"
    - "CNT-FACTORY-DB"
    - "CNT-FACTORY-STORAGE"
    - "CNT-FACTORY-SECURITY"
    - "CNT-FACTORY-OBSERVABILITY"
  components:
    - "CMP-INDEXER-PIPELINE"
    - "CMP-INDEXER-DAEMON"
    - "CMP-WORKER-INDEXER-DB"
    - "CMP-WORKER-INDEXER-REPOSITORY"
    - "CMP-DB-ENGINE"
    - "CMP-SNAPSHOT-STORE"
    - "CMP-SECURITY-GUARDS"
    - "CMP-OBSERVABILITY-METRICS"
  contracts:
    - "CTR-SVC-EMBED"
  invariants:
    - id: INV-JOB-QUEUE-SKIP-LOCKED-AND-COALESCE
      rule: "index_jobs claiming must use PostgreSQL FOR UPDATE SKIP LOCKED with uq_index_jobs_repo_running at-most-one running build per repo (serializing bare-mirror git access), per-repo advisory locking, fenced (id, worker_id, attempts) lease heartbeats/completion/failure, race-free per-(repo_id, branch) superseding crash recovery and retry without UniqueViolation, exponential retry backoff to failed, and uq_index_jobs_repo_branch_queued per-(repo_id, branch) commit coalescing."
      test_binding: "apps/worker-indexer/tests/test_repository_postgres.py::test_job_queue_claim_heartbeat_recovery_backoff_and_coalescing"
    - id: INV-INDEXER-INCREMENTAL-ATOMIC-PUBLISH
      rule: "worker-indexer must reject symlinks/escapes and purge repo-committed index.db{,-wal,-shm,-journal} sidecars before seeding prior snapshots from SnapshotStore (branch latest falling back to default_branch latest, explicitly catching compression.zstd.ZstdError and verifying PRAGMA quick_check fail-open, writing via O_NOFOLLOW + atomic replace), run offline-safe eidos index sync --no-semantic --json and fail-open remote eidos index semantic sync --json (HF_HUB_OFFLINE=1, skipping cleanly when EMBED_INTERNAL_TOKEN is unset), export SQLite via backup() with containment and PRAGMA quick_check, upload content-addressed .zst/.gz objects before fenced atomic PG commit with per-(repo_id, branch) update_latest=is_branch_head monotonicity, prune retained DB rows per (repo_id, branch) while protecting cross-branch shared object keys, and sweep unreferenced objects asynchronously via dedicated-lock (ORPHAN_GC_LEADER_LOCK_KEY) grace-aged orphan GC (default immediate_storage_delete=False)."
      test_binding: "apps/worker-indexer/tests/test_indexer_pipeline.py::test_incremental_seed_build_upload_atomic_commit_and_gc"
    - id: INV-INDEXER-PORTAL-BUILD-AND-GC
      rule: "When effective portal_enabled is true, worker-indexer must run eidos portal build -p eidos -o <export>/portal fail-open to portal_warning (scrubbing secrets), reject symlinks, FIFOs/special files, traversal paths, and oversized bundles, upload non-HTML assets before index.html under immutable content-addressed portals/{slug_part}--{id}/{sha}-{build_id} prefixes, support trailing-'/' prefix expansion via delete_pruned_snapshot_keys, and sweep grace-aged unreferenced portals/ objects in dedicated-lock OrphanGarbageCollector with trailing-'/' boundary matching."
      test_binding: "apps/worker-indexer/tests/test_indexer_pipeline.py::test_portal_build_upload_fail_open_prune_and_gc"
    - id: INV-INDEXER-MIRROR-LRU-AND-POLLER
      rule: "MirrorCache must enforce bounded disk budgets via out-of-lock LRU eviction using hardened git flags (including core.symlinks=false, GIT_CONFIG_GLOBAL=/dev/null, GIT_CONFIG_NOSYSTEM=1), atomic staging init, corrupt-pack quarantine, per-repo locks with unique per-job scratch refs, and ephemeral 0o700 GIT_ASKPASS gated by validate_secret_env_ref + ALLOWED_SECRET_ENVS, and RepoPoller must acquire POLLER_LEADER_LOCK_KEY, exclude poll_interval_seconds<=0 repos in SQL, poll concurrently via git ls-remote --heads with match_tracked_branches, jitter, legacy last_remote_sha upgrade fallback, and backoff, and enqueue per-branch jobs whenever a tracked branch HEAD changes."
      test_binding: "apps/worker-indexer/tests/test_poller_and_cache.py::test_mirror_lru_eviction_and_leader_elected_poller"
    - id: INV-INDEXER-GITHUB-APP-TOKEN-AUTH
      rule: "GitHubAppTokenManager must sign short-lived (<=600s) RS256 JWTs from unencrypted >=2048-bit PKCS#1/PKCS#8 RSA keys, scope installation token mint requests and cache keys by permissions (read-only contents:read by default vs administration:write strictly for webhook provisioning) per (api_base_url, app_id, installation_id, key_source_kind, key_ref, permissions) with proactive refresh before expiry, DNS-resolved IP SSRF validation, and redirect refusal, redact PEMs/JWTs/tokens from all errors and logs, pass tokens strictly via 0o700 GIT_ASKPASS (x-access-token) only on remote fetches with race-safe single 401 retry, and preserve backward-compatible token_env PAT auth."
      test_binding: "apps/worker-indexer/tests/test_github_app.py::test_github_app_token_cache_refresh_redaction_and_git_askpass"
    - id: INV-DB-WORKER-INDEXER-MIGRATIONS
      rule: "apps/worker-indexer/alembic/alembic.ini (script_location = %(here)s/migrations, version_table=alembic_version_worker_indexer, python -m worker_indexer.db.migrate, apps/worker-indexer/scripts/{migrate.sh,makemigrations.sh}) must use autogenerated Alembic migrations (0001_initial.py, 0002_multi_branch_snapshots_and_jobs.py with deduplicating downgrade, 0003_add_portal_metadata.py, 0004_optimize_index_jobs_indexes.py) with sibling exclude_tables filtering (including forge_credentials, zero raw .sql files), own strictly the 3 worker-indexer tables (snapshots with uq_snapshots_repo_branch_latest, snapshots_repo_branch_commit_schema_key, and nullable portal_prefix/portal_built_at/portal_warning, index_jobs with uq_index_jobs_repo_branch_queued, uq_index_jobs_repo_running, idx_index_jobs_snapshot_id, and partial idx_index_jobs_claim WHERE status='queued', repo_poll_state with JSONB branch_heads) with zero cross-service foreign keys in parity with isolated WORKER_INDEXER_METADATA, and emit clean offline SQL."
      test_binding: "apps/worker-indexer/tests/test_migrations.py::test_worker_indexer_alembic_migrations_offline_sql_and_model_parity"
    - id: INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE
      rule: "DiscoveryRunner must acquire DISCOVERY_LEADER_LOCK_KEY, enforce same-origin pagination without redirects and DNS-resolved IP SSRF validation, validate strict positive numeric GitLab forge_project_id, apply topic/ReDoS-safe regex/eidos/ filters with bounded concurrency, handle 429/403 primary and secondary rate limits with shared fan-out abort, Retry-After exponential backoff, and secret redaction, catch post-listing DB/concurrency errors with guaranteed next_sync_at backoff, never hijack manually registered repos, migrate single-default tracked_branches and enqueue rebuilds on default-branch rename, auto-disable archived or deleted owned repos only after clean full syncs preserving history and audit_events, and optionally verify/provision push webhooks."
      test_binding: "apps/worker-indexer/tests/test_discovery.py::test_discovery_pagination_filters_backoff_webhooks_and_leader_lock"
    - id: INV-DISCOVERY-GITHUB-APP-AND-CRED-PROFILES
      rule: "worker-indexer must resolve credential_profile_id cleanly across MirrorCache, IncrementalSnapshotBuilder, RepoPoller, and DiscoveryRunner (failing closed on missing or forge-mismatched profiles), authenticate GitHub Org discovery via GitHubAppTokenManager with single 401 refresh retry when using a github_app profile (inheriting profile api_base_url when source omits it), propagate credential_profile_id with token_env=None onto newly registered discovered repos while preserving manual overrides, strictly use webhook_token_env (failing closed into webhook_errors if invalid/missing) when set or fall back to resolved discovery auth headers otherwise, and redact all minted tokens, JWTs, PEMs, and webhook tokens from errors and logs."
      test_binding: "apps/worker-indexer/tests/test_discovery.py::test_discovery_github_app_credential_profile_and_webhook_token"
---
# Capability: Distributed PG Job Queue, Incremental Indexer & Poller

## Job To Be Done (JTBD)
Continuously build and publish verified Eidos SQLite snapshots across 100+ repositories and their tracked branches using stateless, horizontally scalable `CNT-WORKER-INDEXER` pods driven by a PostgreSQL 18 `FOR UPDATE SKIP LOCKED` job queue (`CMP-WORKER-INDEXER-REPOSITORY`, `uq_index_jobs_repo_branch_queued` per-branch coalescing with `uq_index_jobs_repo_running` per-repo mirror serialization), bounded-disk LRU bare Git mirrors (supporting inline or reusable profile-based PAT `token_env` and auto-rotated GitHub App installation tokens), incremental prior-snapshot seeding, remote semantic indexing over `CTR-SVC-EMBED`, atomic per-branch snapshot publishing (`uq_snapshots_repo_branch_latest`), leader-elected concurrent `git ls-remote --heads` polling, and leader-elected GitHub Org / GitLab Group auto-discovery.

## Active Invariants
- `INV-JOB-QUEUE-SKIP-LOCKED-AND-COALESCE`
- `INV-INDEXER-INCREMENTAL-ATOMIC-PUBLISH`
- `INV-INDEXER-PORTAL-BUILD-AND-GC`
- `INV-INDEXER-MIRROR-LRU-AND-POLLER`
- `INV-INDEXER-GITHUB-APP-TOKEN-AUTH`
- `INV-DB-WORKER-INDEXER-MIGRATIONS`
- `INV-DISCOVERY-LEADER-BACKOFF-AND-DISABLE`
- `INV-DISCOVERY-GITHUB-APP-AND-CRED-PROFILES`
