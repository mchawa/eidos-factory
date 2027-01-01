"""Stateless background indexing worker, LRU mirror cache, poller, and :8083 ops server."""

from __future__ import annotations

from worker_indexer.api.health import HealthResponse, IndexerMetrics, ReadyResponse, build_indexer_health_app
from worker_indexer.config.settings import IndexerWorkerConfig, load_worker_config_from_env
from worker_indexer.repositories import PostgresWorkerIndexerRepository, WorkerIndexerRepository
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
from worker_indexer.services.discovery import (
    DiscoveredRepo,
    DiscoveryCycleResult,
    DiscoveryRunner,
    DiscoverySyncResult,
    ForgeAuthHeaderProvider,
    ForgeDiscoveryClient,
    ForgeDiscoveryError,
    ForgeRateLimitError,
    GitHubDiscoveryClient,
    GitLabDiscoveryClient,
)
from worker_indexer.services.github_app import (
    CachedInstallationToken,
    GitHubAppAuthError,
    GitHubAppTokenManager,
    RSAPrivateKey,
    parse_rsa_private_key_pem,
    sign_rs256_jwt,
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
    "CachedInstallationToken",
    "CheckedOutWorktree",
    "DiscoveredRepo",
    "DiscoveryCycleResult",
    "DiscoveryRunner",
    "DiscoverySyncResult",
    "ForgeAuthHeaderProvider",
    "ForgeDiscoveryClient",
    "ForgeDiscoveryError",
    "ForgeRateLimitError",
    "GitHubAppAuthError",
    "GitHubAppTokenManager",
    "GitHubDiscoveryClient",
    "GitLabDiscoveryClient",
    "HealthResponse",
    "IncrementalSnapshotBuilder",
    "IndexerError",
    "IndexerMetrics",
    "IndexerWorker",
    "IndexerWorkerConfig",
    "JobOutcome",
    "JobOutcomeStatus",
    "LeaseLostError",
    "MirrorCache",
    "MirrorCacheError",
    "OrphanGCResult",
    "OrphanGarbageCollector",
    "PollCycleResult",
    "PostgresWorkerIndexerRepository",
    "PublishedSnapshotResult",
    "RSAPrivateKey",
    "ReadyResponse",
    "RepoPoller",
    "SeedOutcome",
    "SnapshotBuildError",
    "WorkerIndexerRepository",
    "build_indexer_health_app",
    "build_worker_runtime",
    "export_clean_sqlite_backup",
    "load_worker_config_from_env",
    "minimal_subprocess_env",
    "parse_rsa_private_key_pem",
    "resolve_repo_clone_source",
    "serve_worker_indexer",
    "sign_rs256_jwt",
    "validate_commit_sha",
]
