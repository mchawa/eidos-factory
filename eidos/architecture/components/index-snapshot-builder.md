---
type: tech/component
id: CMP-INDEX-SNAPSHOT-BUILDER
title: "Multi-Repo Index Snapshot Builder, Store & Poller"
container: CNT-FACTORY-INDEX-SERVICE
status: active
source_path: "apps/index-service/src/index_service/services/snapshots.py"
domain: DOM-ORCHESTRATION
---
# Component: Multi-Repo Index Snapshot Builder, Store & Poller

## Responsibility
Implements DB-free multi-repository Eidos index snapshot building, atomic persistence, retention/LRU eviction, configuration persistence, and optional Git polling across repositories managed by `CNT-FACTORY-INDEX-SERVICE`. Maintains configurable-depth Git mirrors (`DEFAULT_HISTORY_DEPTH = 500`, bounded `1..100000`) and bounded LRU per-SHA `git worktree` checkouts (`DEFAULT_MAX_WORKTREES_PER_REPO = 4`) using `shell=False` subprocesses with minimal allowlisted environments and ephemeral `0o700` `GIT_ASKPASS` credentials resolved from `token_env` (never persisting raw tokens or embedded URL credentials). Runs `eidos index sync --no-semantic` (and `eidos index semantic sync --model-dir <PATH>` when Harrier embeddings are enabled), exports consistent SQLite snapshots via SQLite online backup, compresses artifacts with stdlib `compression.zstd` and `gzip`, computes uncompressed and wire SHA-256 digests (`SnapshotManifest`), publishes atomically keyed by `(repo_id, commit_sha, schema_version, embedding_schema_version)`, enforces per-repo snapshot retention (`DEFAULT_MAX_SNAPSHOTS = 5`), persists sanitized multi-repo config atomically to `<snapshot_dir>/admin_config.json` (`0o600`), and optionally polls upstream default branches via `git ls-remote` (`poll_once` / `start_poller`) within a bounded rebuild queue (`DEFAULT_MAX_REBUILD_QUEUE = 4`).

## Key Responsibilities & Collaborators
- **Primary Role**: Owns `SnapshotStore` / `FilesystemSnapshotStore`, `IndexSnapshotBuilder`, `SnapshotManifest`, `RepoIndexConfig`, headless YAML/JSON config loading (`load_repos_config_file`), and clone/env validation helpers (`validate_clone_url`, `validate_env_var_ref`, `default_clone_url_for_repo`).
- **Collaborators**: Wired into `CMP-INDEX-SERVICE-CLIENT` (`build_index_http_app` and `ReadOnlyIndexService` worktree routing) and invoked by `CMP-FACTORY-CLI-APP` (`serve-index` and `build-index-snapshot`).

## Public Surface
- `DEFAULT_HISTORY_DEPTH`
- `DEFAULT_MAX_REBUILD_QUEUE`
- `DEFAULT_MAX_SNAPSHOTS`
- `DEFAULT_MAX_WORKTREES_PER_REPO`
- `DEFAULT_SNAPSHOT_TIMEOUT_SECONDS`
- `FilesystemSnapshotStore`
- `IndexSnapshotBuilder`
- `RepoIndexConfig`
- `SnapshotManifest`
- `SnapshotStore`
- `default_clone_url_for_repo`
- `load_repos_config_file`
- `validate_clone_url`
- `validate_env_var_ref`

## Design Constraints & Operational Notes
- **DB-Free & Env-Ref-Only**: Never connects to PostgreSQL or persists raw secrets; `admin_config.json` and `RepoIndexConfig` carry only validated env-var names (`token_env`, `webhook_secret_env`).
- **Read-Only Immutability**: Published snapshots are immutable files verified by both uncompressed and compressed wire SHA-256 digests and never accept uploads or writebacks from workers or developers.
