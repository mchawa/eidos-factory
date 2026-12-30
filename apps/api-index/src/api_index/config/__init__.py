"""Configuration layer for api-index."""

from __future__ import annotations

from api_index.config.settings import (
    DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS,
    DEFAULT_EMBED_PROXY_TIMEOUT_SECONDS,
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_MAX_BULK_BODY_BYTES,
    DEFAULT_MAX_BULK_REPOS,
    DEFAULT_MAX_WEBHOOK_BYTES,
    DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS,
    DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS,
    ApiIndexSettings,
    load_api_index_settings_from_env,
    parse_bool_env,
    parse_positive_float_env,
)

__all__ = [
    "DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS",
    "DEFAULT_EMBED_PROXY_TIMEOUT_SECONDS",
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_MAX_BULK_BODY_BYTES",
    "DEFAULT_MAX_BULK_REPOS",
    "DEFAULT_MAX_WEBHOOK_BYTES",
    "DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS",
    "DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS",
    "ApiIndexSettings",
    "load_api_index_settings_from_env",
    "parse_bool_env",
    "parse_positive_float_env",
]
