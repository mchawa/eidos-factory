"""Runtime services layer for svc-embed (worker pool and optional S3/RustFS model cache sync)."""

from __future__ import annotations

from svc_embed.services.model_seed import (
    ModelSeedError,
    ModelSeedResult,
    seed_model_to_store,
)
from svc_embed.services.model_sync import (
    MODEL_MANIFEST_FILENAME,
    MODEL_MANIFEST_SCHEMA_VERSION,
    ModelIntegrityError,
    ModelManifest,
    ModelManifestFile,
    ModelSyncResult,
    sync_model_cache_from_store,
)
from svc_embed.services.pool import (
    DEFAULT_EMBED_WORKERS,
    DEFAULT_MAX_EMBED_BATCH_SIZE,
    DEFAULT_MAX_EMBED_TEXT_CHARS,
    DEFAULT_MAX_QUEUE_DEPTH,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    DEFAULT_STARTUP_TIMEOUT_SECONDS,
    EmbeddingPoolError,
    EmbeddingPoolOverloadedError,
    EmbeddingWorkerPool,
    create_pool_from_env,
)

__all__ = [
    "DEFAULT_EMBED_WORKERS",
    "DEFAULT_MAX_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_EMBED_TEXT_CHARS",
    "DEFAULT_MAX_QUEUE_DEPTH",
    "DEFAULT_REQUEST_TIMEOUT_SECONDS",
    "DEFAULT_STARTUP_TIMEOUT_SECONDS",
    "MODEL_MANIFEST_FILENAME",
    "MODEL_MANIFEST_SCHEMA_VERSION",
    "EmbeddingPoolError",
    "EmbeddingPoolOverloadedError",
    "EmbeddingWorkerPool",
    "ModelIntegrityError",
    "ModelManifest",
    "ModelManifestFile",
    "ModelSeedError",
    "ModelSeedResult",
    "ModelSyncResult",
    "create_pool_from_env",
    "seed_model_to_store",
    "sync_model_cache_from_store",
]
