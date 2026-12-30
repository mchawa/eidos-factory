"""Service-layer modules (token auth, rate limiting, push webhooks, embedding proxy) for api-index."""

from __future__ import annotations

from api_index.services.auth import (
    ADMIN_TOKEN_PREFIX,
    BOOTSTRAP_ADMIN_PRINCIPAL_ID,
    READ_TOKEN_PREFIX,
    AuthenticatedPrincipal,
    AuthError,
    RateLimitDecision,
    TokenAuthenticator,
    TokenRateLimiter,
    extract_bearer_token,
    generate_api_token,
    hash_api_token,
    verify_api_token_hash,
)
from api_index.services.embed_proxy import (
    DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS,
    DEFAULT_EMBED_REQUEST_TIMEOUT_SECONDS,
    EmbedHealthStatus,
    EmbedProxyClient,
    EmbedProxyError,
)
from api_index.services.webhooks import (
    ForgeConfigurationError,
    ForgeWebhookAuthError,
    ForgeWebhookError,
    PushEvent,
    extract_unverified_repo_slug,
    verify_and_parse_github_push,
    verify_and_parse_gitlab_push,
)

__all__ = [
    "ADMIN_TOKEN_PREFIX",
    "BOOTSTRAP_ADMIN_PRINCIPAL_ID",
    "DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS",
    "DEFAULT_EMBED_REQUEST_TIMEOUT_SECONDS",
    "READ_TOKEN_PREFIX",
    "AuthError",
    "AuthenticatedPrincipal",
    "EmbedHealthStatus",
    "EmbedProxyClient",
    "EmbedProxyError",
    "ForgeConfigurationError",
    "ForgeWebhookAuthError",
    "ForgeWebhookError",
    "PushEvent",
    "RateLimitDecision",
    "TokenAuthenticator",
    "TokenRateLimiter",
    "extract_bearer_token",
    "extract_unverified_repo_slug",
    "generate_api_token",
    "hash_api_token",
    "verify_and_parse_github_push",
    "verify_and_parse_gitlab_push",
    "verify_api_token_hash",
]
