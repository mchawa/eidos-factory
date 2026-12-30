"""DB-free stateless warm Harrier ONNX embedding worker pool HTTP service (CNT-SVC-EMBED)."""

from __future__ import annotations

from svc_embed.api import (
    DEFAULT_MAX_EMBED_BODY_BYTES,
    INTERNAL_TOKEN_ENV,
    SERVICE_NAME,
    EmbedRequest,
    EmbedResponse,
    HealthResponse,
    ReadyResponse,
    build_svc_embed_app,
    serve_svc_embed,
)
from svc_embed.config import SvcEmbedSettings, load_svc_embed_settings
from svc_embed.services import (
    DEFAULT_EMBED_WORKERS,
    DEFAULT_MAX_EMBED_BATCH_SIZE,
    DEFAULT_MAX_EMBED_TEXT_CHARS,
    DEFAULT_MAX_QUEUE_DEPTH,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    DEFAULT_STARTUP_TIMEOUT_SECONDS,
    EmbeddingPoolError,
    EmbeddingPoolOverloadedError,
    EmbeddingWorkerPool,
    ModelSyncResult,
    create_pool_from_env,
    sync_model_cache_from_store,
)

__all__ = [
    "DEFAULT_EMBED_WORKERS",
    "DEFAULT_MAX_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_EMBED_BODY_BYTES",
    "DEFAULT_MAX_EMBED_TEXT_CHARS",
    "DEFAULT_MAX_QUEUE_DEPTH",
    "DEFAULT_REQUEST_TIMEOUT_SECONDS",
    "DEFAULT_STARTUP_TIMEOUT_SECONDS",
    "INTERNAL_TOKEN_ENV",
    "SERVICE_NAME",
    "EmbedRequest",
    "EmbedResponse",
    "EmbeddingPoolError",
    "EmbeddingPoolOverloadedError",
    "EmbeddingWorkerPool",
    "HealthResponse",
    "ModelSyncResult",
    "ReadyResponse",
    "SvcEmbedSettings",
    "build_svc_embed_app",
    "create_pool_from_env",
    "load_svc_embed_settings",
    "serve_svc_embed",
    "sync_model_cache_from_store",
]
