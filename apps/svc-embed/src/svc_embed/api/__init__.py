"""HTTP API layer for svc-embed (CTR-SVC-EMBED)."""

from __future__ import annotations

from svc_embed.api.app import (
    DEFAULT_MAX_EMBED_BODY_BYTES,
    INTERNAL_TOKEN_ENV,
    SERVICE_NAME,
    build_svc_embed_app,
    serve_svc_embed,
)
from svc_embed.api.schemas import (
    EmbedRequest,
    EmbedResponse,
    HealthResponse,
    ReadyResponse,
)

__all__ = [
    "DEFAULT_MAX_EMBED_BODY_BYTES",
    "INTERNAL_TOKEN_ENV",
    "SERVICE_NAME",
    "EmbedRequest",
    "EmbedResponse",
    "HealthResponse",
    "ReadyResponse",
    "build_svc_embed_app",
    "serve_svc_embed",
]
