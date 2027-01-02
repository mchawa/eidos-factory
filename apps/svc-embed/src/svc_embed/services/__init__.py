"""Runtime services layer for svc-embed (Harrier ONNX pool, OpenAI-compatible HTTP backend, and model cache sync)."""

from __future__ import annotations

from svc_embed.services.harrier import (
    HARRIER_ARTIFACT_MANIFEST,
    HARRIER_EMBEDDING_DIM,
    HARRIER_HF_REVISION,
    HARRIER_MODEL_ID,
    HarrierArtifactError,
    HarrierEmbeddingEngine,
    download_harrier_artifacts,
    format_harrier_query,
)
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
from svc_embed.services.openai_compat import (
    DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES,
    EmbedBatchResult,
    OpenAICompatEmbedBackend,
    create_openai_compat_backend_from_env,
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
    "DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES",
    "HARRIER_ARTIFACT_MANIFEST",
    "HARRIER_EMBEDDING_DIM",
    "HARRIER_HF_REVISION",
    "HARRIER_MODEL_ID",
    "MODEL_MANIFEST_FILENAME",
    "MODEL_MANIFEST_SCHEMA_VERSION",
    "EmbedBatchResult",
    "EmbeddingPoolError",
    "EmbeddingPoolOverloadedError",
    "EmbeddingWorkerPool",
    "HarrierArtifactError",
    "HarrierEmbeddingEngine",
    "ModelIntegrityError",
    "ModelManifest",
    "ModelManifestFile",
    "ModelSeedError",
    "ModelSeedResult",
    "ModelSyncResult",
    "OpenAICompatEmbedBackend",
    "create_openai_compat_backend_from_env",
    "create_pool_from_env",
    "download_harrier_artifacts",
    "format_harrier_query",
    "seed_model_to_store",
    "sync_model_cache_from_store",
]
