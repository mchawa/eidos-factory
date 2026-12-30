"""Core indexing services subpackage (mirror cache, snapshot builder, poller, worker daemon)."""

from __future__ import annotations

from worker_indexer.services.builder import (
    BuildArtifacts,
    IncrementalSnapshotBuilder,
    LeaseLostError,
    OrphanGarbageCollector,
    OrphanGCResult,
    PublishedSnapshotResult,
    SeedOutcome,
    SnapshotBuildError,
    export_clean_sqlite_backup,
)
from worker_indexer.services.mirror_cache import (
    HARDENED_GIT_FLAGS,
    CheckedOutWorktree,
    IndexerError,
    MirrorCache,
    MirrorCacheError,
    minimal_subprocess_env,
    resolve_repo_clone_source,
    validate_commit_sha,
)
from worker_indexer.services.poller import PollCycleResult, RepoPoller
from worker_indexer.services.worker import (
    IndexerWorker,
    JobOutcome,
    JobOutcomeStatus,
    build_worker_runtime,
    serve_worker_indexer,
)

__all__ = [
    "HARDENED_GIT_FLAGS",
    "BuildArtifacts",
    "CheckedOutWorktree",
    "IncrementalSnapshotBuilder",
    "IndexerError",
    "IndexerWorker",
    "JobOutcome",
    "JobOutcomeStatus",
    "LeaseLostError",
    "MirrorCache",
    "MirrorCacheError",
    "OrphanGCResult",
    "OrphanGarbageCollector",
    "PollCycleResult",
    "PublishedSnapshotResult",
    "RepoPoller",
    "SeedOutcome",
    "SnapshotBuildError",
    "build_worker_runtime",
    "export_clean_sqlite_backup",
    "minimal_subprocess_env",
    "resolve_repo_clone_source",
    "serve_worker_indexer",
    "validate_commit_sha",
]
