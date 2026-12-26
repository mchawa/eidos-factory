"""Eidos Factory DB-free multi-repo index snapshot, warm embedding, and context service."""

from factory_core.contracts.index import BlastConfidence, ContextTier, IndexServiceError
from index_service.api.app import DEFAULT_MAX_INDEX_BODY_BYTES, build_index_http_app
from index_service.services.embeddings import (
    DEFAULT_EMBED_TIMEOUT_SECONDS,
    DEFAULT_MAX_CONCURRENT_EMBEDS,
    DEFAULT_MAX_EMBED_BATCH_SIZE,
    DEFAULT_MAX_EMBED_TEXT_CHARS,
    EmbeddingServer,
    EmbeddingServerError,
)
from index_service.services.service import ReadOnlyIndexService
from index_service.services.snapshots import (
    DEFAULT_HISTORY_DEPTH,
    DEFAULT_MAX_REBUILD_QUEUE,
    DEFAULT_MAX_SNAPSHOTS,
    DEFAULT_MAX_WORKTREES_PER_REPO,
    DEFAULT_SNAPSHOT_TIMEOUT_SECONDS,
    FilesystemSnapshotStore,
    IndexSnapshotBuilder,
    RepoIndexConfig,
    SnapshotManifest,
    SnapshotStore,
    default_clone_url_for_repo,
    load_repos_config_file,
    validate_clone_url,
    validate_env_var_ref,
)

__all__ = [
    "DEFAULT_EMBED_TIMEOUT_SECONDS",
    "DEFAULT_HISTORY_DEPTH",
    "DEFAULT_MAX_CONCURRENT_EMBEDS",
    "DEFAULT_MAX_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_EMBED_TEXT_CHARS",
    "DEFAULT_MAX_INDEX_BODY_BYTES",
    "DEFAULT_MAX_REBUILD_QUEUE",
    "DEFAULT_MAX_SNAPSHOTS",
    "DEFAULT_MAX_WORKTREES_PER_REPO",
    "DEFAULT_SNAPSHOT_TIMEOUT_SECONDS",
    "BlastConfidence",
    "ContextTier",
    "EmbeddingServer",
    "EmbeddingServerError",
    "FilesystemSnapshotStore",
    "IndexServiceError",
    "IndexSnapshotBuilder",
    "ReadOnlyIndexService",
    "RepoIndexConfig",
    "SnapshotManifest",
    "SnapshotStore",
    "build_index_http_app",
    "default_clone_url_for_repo",
    "load_repos_config_file",
    "validate_clone_url",
    "validate_env_var_ref",
]
