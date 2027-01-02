---
type: tech/component
id: CMP-INDEXER-PIPELINE
title: "Incremental Snapshot Builder, Mirror Cache & Orphan GC"
container: CNT-WORKER-INDEXER
status: active
source_path:
  - "apps/worker-indexer/src/worker_indexer/services/builder.py"
  - "apps/worker-indexer/src/worker_indexer/services/github_app.py"
  - "apps/worker-indexer/src/worker_indexer/services/mirror_cache.py"
domain: DOM-REMOTE-INDEXING
---
# Component: Incremental Snapshot Builder, Mirror Cache & Orphan GC

## Responsibility
Implements the end-to-end incremental snapshot build pipeline (`IncrementalSnapshotBuilder`), bounded-disk LRU bare Git mirror cache (`MirrorCache`), pure-stdlib RS256 GitHub App JWT signer and thread-safe installation token cache (`GitHubAppTokenManager`, `sign_rs256_jwt`, `parse_rsa_private_key_pem`), and leader-locked grace-aged orphan object garbage collector (`OrphanGarbageCollector`).

Maintains shallow bare mirrors under `{INDEXER_WORK_DIR}/mirrors/` with hardened Git flags (`HARDENED_GIT_FLAGS` including `-c core.symlinks=false`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `protocol.file.allow=never` on remote fetches, process-group isolation via `start_new_session=True` + `os.killpg` on timeout/cancellation), atomic staging init (`.init-repo-*` + `os.replace`), startup sweeping of orphan worktrees/tmp/staging/quarantine/headless dirs, corrupt-pack/stale-lockfile quarantine & re-clone, out-of-lock LRU disk eviction, per-`repo_id` `repo_async_lock` + thread lock serialization, unique per-job scratch refs `refs/eidos/job-{job_id}` cleaned up in `finally`, and ephemeral `0o700` `GIT_ASKPASS` gated by `validate_secret_env_ref` + `ALLOWED_SECRET_ENVS` (inline or `credential_profile` PAT mode) or `validate_github_app_config` + `ALLOWED_SECRET_FILE_DIRS` (inline or `credential_profile` GitHub App installation token mode with permission-scoped `GITHUB_APP_PERMISSIONS_READ` vs `GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN` cache keys, DNS-resolved IP SSRF validation via `validate_resolved_url_ips` + `trust_env=False`, normalizing profile `api_base_url` for GHES `/api/v3`, failing closed on missing or forge-mismatched profiles, minting strictly for remote operations with proactive refresh, race-safe 401 invalidation + single retry, and strict redaction). Exposes tab-parsed `MirrorCache.ls_remote_heads` (`git ls-remote --heads`), tracks `is_branch_head` alongside `is_default_head` on `CheckedOutWorktree`/`BuildArtifacts`/`PublishedSnapshotResult`, checks out ephemeral detached worktrees, validates & sanitizes `eidos`, `eidos/.cache`, and `index.db{,-wal,-shm,-journal}` against symlinks/escapes/committed DB sidecars, seeds prior `.zst` snapshots fail-open from `SnapshotStore` (branch latest falling back to `default_branch` latest, explicitly catching `compression.zstd.ZstdError`, verifying `PRAGMA quick_check` on read-only URI connection, writing via `O_NOFOLLOW | O_EXCL` + atomic `os.replace`), runs offline-safe `eidos index sync --no-semantic --json` (`HF_HUB_OFFLINE=1`, `EIDOS_NO_UPDATE_CHECK=1`), fail-open remote `eidos index semantic sync --json` against `svc-embed` (skipping cleanly with `embedding_warning` when `EMBED_INTERNAL_TOKEN` is unset), and optional fail-open `eidos portal build -p eidos -o <export>/portal --no-single-file` (rejecting symlinked `eidos/`, FIFOs/special files, and traversal paths before spawning/uploading, computing a deterministic 16-hex SHA-256 bundle `build_id` for immutable `portals/{slug_part}--{id}/{commit_sha}-{build_id}` prefixes, and recording `portal_warning` on CLI/timeout/symlink/traversal/upload failure), exports SQLite via `export_clean_sqlite_backup(..., worktree_root=...)` (`sqlite3.Connection.backup()` with containment + `PRAGMA quick_check`), compresses `.zst` and `.gz` with SHA-256 digests, and uploads immutable content-addressed snapshot keys (`snapshots/{slug_part}--{id}/...`) plus validated static portal assets (non-HTML assets concurrently bounded by `PORTAL_TRANSFER_CONCURRENCY = 16`, `index.html` strictly last) to `SnapshotStore`. Exposes shared `delete_pruned_snapshot_keys` for trailing-`/` portal-prefix expansion, and runs `OrphanGarbageCollector` under dedicated `ORPHAN_GC_LEADER_LOCK_KEY` (`-4540742`) sweeping grace-aged (`>= max(orphan_min_age_seconds, 3600, 2 * lease_seconds)`) unreferenced objects under both `snapshots/` and `portals/` using `O(1)` 3-segment portal prefix lookup and bounded concurrent deletions.

## Public Surface
- `ORPHAN_GC_LEADER_LOCK_KEY`
- `IncrementalSnapshotBuilder`
- `BuildArtifacts`
- `PublishedSnapshotResult`
- `SeedOutcome`
- `SnapshotBuildError`
- `LeaseLostError`
- `PORTAL_TRANSFER_CONCURRENCY`
- `delete_pruned_snapshot_keys`
- `export_clean_sqlite_backup`
- `OrphanGarbageCollector`
- `OrphanGCResult`
- `MirrorCache`
- `MirrorCacheError`
- `IndexerError`
- `CheckedOutWorktree`
- `HARDENED_GIT_FLAGS`
- `minimal_subprocess_env`
- `resolve_repo_clone_source`
- `validate_commit_sha`
- `CachedInstallationToken`
- `DnsResolver`
- `GITHUB_APP_PERMISSIONS_READ`
- `GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN`
- `GitHubAppAuthError`
- `GitHubAppTokenManager`
- `RSAPrivateKey`
- `parse_rsa_private_key_pem`
- `sign_rs256_jwt`
- `validate_resolved_url_ips`
- `DEFAULT_GITHUB_API_BASE_URL`
- `DEFAULT_GITHUB_API_TIMEOUT_SECONDS`
- `DEFAULT_GITHUB_API_VERSION`
- `DEFAULT_JWT_IAT_SKEW_SECONDS`
- `DEFAULT_JWT_TTL_SECONDS`
- `DEFAULT_REFRESH_SKEW_SECONDS`
- `MAX_GITHUB_API_RESPONSE_BYTES`
- `MAX_JWT_LIFETIME_SECONDS`
- `MAX_RSA_KEY_BITS`
