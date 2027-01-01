---
type: delta/mutation
id: DLT-MULTI-BRANCH-SNAPSHOTS-SUPPORT-MULTI-BRANCH-SNAPSHOT-C8DA
title: "Support multi-branch snapshot tracking across api-index, worker-indexer, and web-console"
status: applied
intent:
  kind: feature
  motivation: "Allow repositories to track multiple exact branches and glob patterns (such as ['main', 'release/*']) with independent per-(repo_id, branch) snapshots, job coalescing, webhooks, polling, retention pruning, API lookup, and operator UI management while preserving default_branch backward compatibility."
mutations:
  - operation: modify
    target: CMP-SECURITY-GUARDS
    details: "Add MAX_TRACKED_BRANCHES, validate_branch_pattern, validate_tracked_branches, match_branch_pattern, and match_tracked_branches in factory_core.security.guards."
    expect:
      body:
        contains:
          - "validate_branch_pattern"
          - "match_branch_pattern"
          - "match_tracked_branches"
  - operation: modify
    target: CMP-DB-ENGINE
    details: "Extend RepoRecord/RepoUpsertInput with tracked_branches, RepoPollStateRecord/RepoRecord with branch_heads, and scope enqueue_index_job_in_session conflict coalescing to (repo_id, branch)."
    expect:
      body:
        contains:
          - "tracked_branches"
          - "branch_heads"
          - "(repo_id, branch)"
  - operation: modify
    target: CMP-API-INDEX-DB
    details: "Add repos.tracked_branches JSONB column and Alembic revision 0003_add_repo_tracked_branches.py."
    expect:
      body:
        contains:
          - "tracked_branches"
          - "0003_add_repo_tracked_branches.py"
  - operation: modify
    target: CMP-API-INDEX-REPOSITORY
    details: "Support tracked_branches in repo CRUD, branch-scoped get_latest_snapshot/get_snapshot_by_sha, batched get_branch_latest_snapshots_for_repos, and DISTINCT repo_id count_indexed_repos."
    expect:
      body:
        contains:
          - "tracked_branches"
          - "get_branch_latest_snapshots_for_repos"
  - operation: modify
    target: CMP-API-INDEX-APP
    details: "Expose tracked_branches and branch_snapshots, support optional ?branch=<name> and X-Eidos-Branch on snapshot downloads, and match push webhooks against tracked_branches."
    expect:
      body:
        contains:
          - "tracked_branches"
          - "branch_snapshots"
          - "X-Eidos-Branch"
  - operation: modify
    target: CMP-WORKER-INDEXER-DB
    details: "Add Alembic revision 0002_multi_branch_snapshots_and_jobs.py replacing uq_snapshots_repo_latest with uq_snapshots_repo_branch_latest, scoping snapshots_repo_branch_commit_schema_key and uq_index_jobs_repo_branch_queued per (repo_id, branch), keeping uq_index_jobs_repo_running per repo_id for single-mirror safety, and adding repo_poll_state.branch_heads."
    expect:
      body:
        contains:
          - "uq_snapshots_repo_branch_latest"
          - "uq_index_jobs_repo_branch_queued"
          - "branch_heads"
  - operation: modify
    target: CMP-WORKER-INDEXER-REPOSITORY
    details: "Scope is_latest promotion, get_latest_snapshot, prune_old_snapshots (protecting shared object keys across branches), and fail_job/reclaim_expired_jobs superseding checks per (repo_id, branch); persist branch_heads in record_repo_poll_result."
    expect:
      body:
        contains:
          - "branch_heads"
          - "(repo_id, branch)"
  - operation: modify
    target: CMP-INDEXER-PIPELINE
    details: "Add MirrorCache.ls_remote_heads, track is_branch_head on CheckedOutWorktree/BuildArtifacts/PublishedSnapshotResult, and seed new branches from branch latest falling back to default_branch latest."
    expect:
      body:
        contains:
          - "ls_remote_heads"
          - "is_branch_head"
  - operation: modify
    target: CMP-INDEXER-DAEMON
    details: "Poll matching refs via git ls-remote --heads with match_tracked_branches and pass job.branch into prune_old_snapshots."
    expect:
      body:
        contains:
          - "ls_remote_heads"
          - "match_tracked_branches"
  - operation: modify
    target: CTR-API-INDEX
    details: "Bump CTR-API-INDEX to 1.1.0 documenting ?branch=, X-Eidos-Branch, tracked_branches, branch_snapshots, and tracked-branch webhook matching."
    expect:
      frontmatter:
        version: "1.1.0"
      body:
        contains:
          - "tracked_branches"
          - "branch_snapshots"
          - "X-Eidos-Branch"
  - operation: modify
    target: SCR-REMOTE-INDEX
    details: "Bump SCR-REMOTE-INDEX to 1.1.0 for editing tracked_branches and inspecting/rebuilding per-branch snapshots."
    expect:
      frontmatter:
        version: "1.1.0"
      body:
        contains:
          - "tracked_branches"
          - "per-branch"
  - operation: modify
    target: CAP-SNAPSHOT-DISTRIBUTION
    details: "Bump CAP-SNAPSHOT-DISTRIBUTION to 1.1.0, update snapshot/webhook/migration invariants for multi-branch tracking, and add INV-SECURITY-BRANCH-PATTERN-GLOB."
    expect:
      frontmatter:
        version: "1.1.0"
        technical.invariants.id:
          - "INV-SECURITY-BRANCH-PATTERN-GLOB"
      body:
        contains:
          - "INV-SECURITY-BRANCH-PATTERN-GLOB"
          - "tracked_branches"
  - operation: add
    target: INV-SECURITY-BRANCH-PATTERN-GLOB
    details: "Bind case-sensitive, slash-aware, ReDoS-safe branch pattern validation and glob matching invariant."
    expect:
      frontmatter:
        rule: "case-sensitive"
        test_binding: "packages/factory-core/tests/test_security.py::test_branch_pattern_validation_and_glob_matching"
  - operation: modify
    target: CAP-DISTRIBUTED-INDEXING
    details: "Bump CAP-DISTRIBUTED-INDEXING to 1.1.0 and update job-queue, incremental-publish, mirror/poller, and migration invariants for per-(repo_id, branch) isolation."
    expect:
      frontmatter:
        version: "1.1.0"
      body:
        contains:
          - "uq_index_jobs_repo_branch_queued"
          - "uq_snapshots_repo_branch_latest"
          - "ls-remote --heads"
vcs:
  branch: feat/issue-7-multi-branch-snapshots
  base_commit: db145884925d3a95a7ad8b8773f9af3eb4b3dc4b
---
# SpecDelta: Support multi-branch snapshot tracking across api-index, worker-indexer, and web-console

## Problem Statement
Each repository currently tracks only `default_branch` across push webhooks, `git ls-remote` polling, `snapshots.is_latest` uniqueness, retention pruning, `index_jobs` coalescing, and console inspection/rebuild controls. Teams maintaining long-lived release branches (such as `main` and `release/*`) need independent snapshots built, retained, and served per tracked branch without cross-branch clobbering while staying 100% backward compatible for default-branch clients.

## Non-Goals
- Concurrent builds of two branches of the *same* repository on a single bare mirror directory (`mirrors/repo-{id}.git`); `uq_index_jobs_repo_running` remains scoped per `repo_id` to prevent `.git/*.lock` races while `uq_index_jobs_repo_branch_queued` prevents queued SHA overwrites across branches.
- Server-side glob expansion inside `api-index` (which ships with zero `git` binary); `api-index` enqueues exact branches on `trigger_rebuild=true` and `worker-indexer` `RepoPoller` expands glob patterns via `git ls-remote --heads`.

## Proposed Specification Changes
- `CMP-SECURITY-GUARDS` + `INV-SECURITY-BRANCH-PATTERN-GLOB`: add case-sensitive, slash-boundary-aware (`*` within one segment, `**` across segments, `?` single non-slash char), literal-escaped, $O(|B| \cdot |P|)$ ReDoS-safe branch pattern validation and matching helpers.
- `CMP-DB-ENGINE`: carry `tracked_branches` on `RepoRecord`/`RepoUpsertInput` (defaulting empty/missing values to `(default_branch,)`), carry `branch_heads` on `RepoPollStateRecord`/`RepoRecord`, and coalesce `enqueue_index_job_in_session` on `(repo_id, branch)`.
- `CMP-API-INDEX-DB` / `CMP-API-INDEX-REPOSITORY` / `CMP-API-INDEX-APP` / `CTR-API-INDEX`: add `repos.tracked_branches` JSONB (migration `0003` with backfill to `[default_branch]`), expose `tracked_branches` and `branch_snapshots` summaries, support optional `?branch=<name>` (blank/omitted defaults to `repo.default_branch`) + `X-Eidos-Branch` on `GET /v1/repos/{repo_id}/index-snapshot`, count distinct indexed `repo_id`s, and enqueue push webhooks for any branch matching `tracked_branches` (still ignoring tags and branch deletions).
- `CMP-WORKER-INDEXER-DB` / `CMP-WORKER-INDEXER-REPOSITORY` / `CMP-INDEXER-PIPELINE` / `CMP-INDEXER-DAEMON`: add migration `0002` scoping `uq_snapshots_repo_branch_latest`, `snapshots_repo_branch_commit_schema_key`, and `uq_index_jobs_repo_branch_queued` per `(repo_id, branch)` (with deduplicating `downgrade()`), adding `repo_poll_state.branch_heads` JSONB, keeping `uq_index_jobs_repo_running` per `repo_id`, scoping `is_latest` promotion / `prune_old_snapshots` (protecting keys referenced by other branches) / superseding checks per `(repo_id, branch)`, adding `MirrorCache.ls_remote_heads`, tracking `is_branch_head`, seeding new branches from `default_branch` when no branch snapshot exists, and polling all matching refs.
- `SCR-REMOTE-INDEX` (`apps/web-console`): allow editing `tracked_branches` (single editor and bulk JSON/YAML import) and inspecting/rebuilding per-branch snapshots (`CNT-WEB-CONSOLE` public surface unchanged; covered via `SCR-REMOTE-INDEX`).

## Implementation Plan
1. `packages/factory-core/src/factory_core/security/guards.py` & `__init__.py` (`CMP-SECURITY-GUARDS`): implement `MAX_TRACKED_BRANCHES`, `validate_branch_pattern`, `validate_tracked_branches`, `match_branch_pattern`, and `match_tracked_branches`.
2. `packages/factory-core/src/factory_core/db/{types,engine,__init__}.py` (`CMP-DB-ENGINE`): add `tracked_branches` and `branch_heads` DTO fields/normalization helpers and change `enqueue_index_job_in_session` conflict target to `(repo_id, branch)`.
3. `apps/api-index/src/api_index/db/models.py` & `apps/api-index/alembic/migrations/versions/0003_add_repo_tracked_branches.py` (`CMP-API-INDEX-DB`): add `tracked_branches` JSONB column + backfill migration + downgrade.
4. `apps/api-index/src/api_index/repositories/{protocol,postgres}.py` (`CMP-API-INDEX-REPOSITORY`): wire `tracked_branches`, branch-aware `get_latest_snapshot` / `get_snapshot_by_sha`, `get_branch_latest_snapshots_for_repos`, and `DISTINCT` `count_indexed_repos`.
5. `apps/api-index/src/api_index/api/{app,schemas,routes_client,routes_webhooks,routes_admin}.py` & `apps/api-index/openapi.yaml` (`CMP-API-INDEX-APP`, `CTR-API-INDEX`): wire `tracked_branches`, `branch_snapshots`, `?branch=`, `X-Eidos-Branch`, exact-branch `trigger_rebuild`, and webhook matching.
6. `apps/worker-indexer/src/worker_indexer/db/models.py` & `apps/worker-indexer/alembic/migrations/versions/0002_multi_branch_snapshots_and_jobs.py` (`CMP-WORKER-INDEXER-DB`): add per-branch unique indexes/constraint, `idx_snapshots_repo_branch_built_at`, `repo_poll_state.branch_heads`, and safe deduplicating `downgrade()`.
7. `apps/worker-indexer/src/worker_indexer/repositories/{protocol,postgres}.py` (`CMP-WORKER-INDEXER-REPOSITORY`): update snapshot upsert/lookup/pruning, job superseding checks, and `record_repo_poll_result` for `branch_heads`.
8. `apps/worker-indexer/src/worker_indexer/services/{mirror_cache,builder,poller,worker}.py` (`CMP-INDEXER-PIPELINE`, `CMP-INDEXER-DAEMON`): add `ls_remote_heads`, `is_branch_head`, branch seed fallback, multi-branch `RepoPoller` with `last_remote_sha` upgrade compatibility, and per-branch pruning.
9. `apps/web-console/app/lib/{types,validation,bulk-import}.ts` & `apps/web-console/app/routes/repos.tsx` (`SCR-REMOTE-INDEX`; `CNT-WEB-CONSOLE` unchanged public surface): add `tracked_branches` validation/editing/bulk-import and per-branch snapshot inspection/rebuild actions.
10. Update tests across `packages/factory-core/tests/`, `apps/api-index/tests/`, `apps/worker-indexer/tests/`, and `apps/web-console/tests/`, update living Eidos specs, run `eidos delta verify`, review diff, `eidos delta apply`, and `eidos drift --uncommitted --json`.
