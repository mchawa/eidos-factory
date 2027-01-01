"""Stateless Eidos remote index snapshot, embedding proxy, webhook, and admin HTTP API."""

from __future__ import annotations

from api_index.api.app import (
    ApiIndexMetrics,
    ApiIndexRuntime,
    OrjsonResponse,
    build_api_index_app,
    build_api_index_runtime_from_env,
    serve_api_index,
)
from api_index.api.schemas import (
    CancelJobRequest,
    EmbedRequest,
    EmbedResponse,
    HealthResponse,
    PortalTicketRequest,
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
from api_index.config.settings import ApiIndexSettings, load_api_index_settings_from_env
from api_index.repositories import ApiIndexRepository, PostgresApiIndexRepository
from api_index.services.auth import (
    AuthenticatedPrincipal,
    AuthError,
    TokenAuthenticator,
    TokenRateLimiter,
    generate_api_token,
    hash_api_token,
)
from api_index.services.embed_proxy import EmbedHealthStatus, EmbedProxyClient, EmbedProxyError
from api_index.services.portal import (
    PortalTicket,
    PortalTicketError,
    PortalTicketLogFilter,
    PortalTicketSigner,
    install_portal_access_log_filter,
)
from api_index.services.webhooks import (
    ForgeConfigurationError,
    ForgeWebhookAuthError,
    ForgeWebhookError,
    PushEvent,
    verify_and_parse_github_push,
    verify_and_parse_gitlab_push,
)

__all__ = [
    "ApiIndexMetrics",
    "ApiIndexRepository",
    "ApiIndexRuntime",
    "ApiIndexSettings",
    "AuthError",
    "AuthenticatedPrincipal",
    "CancelJobRequest",
    "EmbedHealthStatus",
    "EmbedProxyClient",
    "EmbedProxyError",
    "EmbedRequest",
    "EmbedResponse",
    "ForgeConfigurationError",
    "ForgeWebhookAuthError",
    "ForgeWebhookError",
    "HealthResponse",
    "OrjsonResponse",
    "PortalTicket",
    "PortalTicketError",
    "PortalTicketLogFilter",
    "PortalTicketRequest",
    "PortalTicketSigner",
    "PostgresApiIndexRepository",
    "PushEvent",
    "ReadyResponse",
    "RebuildRequest",
    "RepoBulkItem",
    "RepoBulkRequest",
    "RepoCreateRequest",
    "RepoUpdateRequest",
    "RetainedSnapshotSummary",
    "SettingsUpdateRequest",
    "TokenAuthenticator",
    "TokenCreateRequest",
    "TokenRateLimiter",
    "build_api_index_app",
    "build_api_index_runtime_from_env",
    "generate_api_token",
    "hash_api_token",
    "install_portal_access_log_filter",
    "load_api_index_settings_from_env",
    "serve_api_index",
    "verify_and_parse_github_push",
    "verify_and_parse_gitlab_push",
]
