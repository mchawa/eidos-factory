"""HTTP API layer (FastAPI app, APIRouters, Pydantic v2 schemas, OpenAPI contract) for api-index."""

from __future__ import annotations

from api_index.api.app import (
    SERVICE_NAME,
    ApiIndexMetrics,
    ApiIndexRuntime,
    build_api_index_app,
    build_api_index_runtime_from_env,
    serve_api_index,
)
from api_index.api.routes_admin import build_admin_router
from api_index.api.routes_client import build_client_router
from api_index.api.routes_webhooks import build_webhook_router
from api_index.api.schemas import (
    CancelJobRequest,
    EmbedRequest,
    EmbedResponse,
    HealthResponse,
    ReadyResponse,
    RebuildRequest,
    RepoBulkItem,
    RepoBulkRequest,
    RepoCreateRequest,
    RepoUpdateRequest,
    RetainedSnapshotSummary,
    SettingsUpdateRequest,
    TokenCreateRequest,
)

__all__ = [
    "SERVICE_NAME",
    "ApiIndexMetrics",
    "ApiIndexRuntime",
    "CancelJobRequest",
    "EmbedRequest",
    "EmbedResponse",
    "HealthResponse",
    "ReadyResponse",
    "RebuildRequest",
    "RepoBulkItem",
    "RepoBulkRequest",
    "RepoCreateRequest",
    "RepoUpdateRequest",
    "RetainedSnapshotSummary",
    "SettingsUpdateRequest",
    "TokenCreateRequest",
    "build_admin_router",
    "build_api_index_app",
    "build_api_index_runtime_from_env",
    "build_client_router",
    "build_webhook_router",
    "serve_api_index",
]
