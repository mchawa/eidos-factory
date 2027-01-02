"""Typed Pydantic v2 environment configuration loader for the stateless api-index HTTP service."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory_core.security import parse_allowed_secret_envs, parse_allowed_secret_file_dirs

DEFAULT_MAX_BODY_BYTES = 256 * 1024
DEFAULT_MAX_WEBHOOK_BYTES = 1024 * 1024
DEFAULT_MAX_BULK_BODY_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_BULK_REPOS = 500
DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS = 2.0
DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS = 0.75
DEFAULT_EMBED_PROXY_TIMEOUT_SECONDS = 35.0
DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS = 3.0
DEFAULT_PORTAL_TICKET_TTL_SECONDS = 3600


def parse_bool_env(raw: str | None, *, default: bool = False) -> bool:
    """Parse a boolean environment variable flag cleanly."""
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def parse_positive_float_env(raw: str | None, *, default: float, minimum: float) -> float:
    """Parse a finite bounded positive float environment variable with safe fallback."""
    if raw is None or not raw.strip():
        return default
    try:
        parsed = float(raw.strip())
    except ValueError:
        return default
    if not math.isfinite(parsed) or parsed < minimum:
        return default
    return parsed


def _parse_bounded_int_env(raw: str | None, *, default: int, minimum: int, maximum: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    if parsed < minimum or parsed > maximum:
        return default
    return parsed


class ApiIndexSettings(BaseModel):
    """Typed Pydantic v2 runtime settings loaded from canonical api-index environment variables."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    database_url: str = Field(min_length=1, repr=False)
    admin_api_token: str | None = Field(default=None, repr=False)
    portal_signing_secret: str | None = Field(default=None, repr=False)
    portal_ticket_ttl_seconds: int = Field(default=DEFAULT_PORTAL_TICKET_TTL_SECONDS, ge=60, le=86_400)
    embed_service_url: str | None = None
    embed_internal_token: str | None = Field(default=None, repr=False)
    embed_proxy_timeout_seconds: float = Field(default=DEFAULT_EMBED_PROXY_TIMEOUT_SECONDS, ge=1.0)
    embed_health_timeout_seconds: float = Field(default=DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS, ge=0.5)
    allowed_secret_envs: frozenset[str] | None = None
    allowed_secret_file_dirs: tuple[str, ...] | None = None
    allow_private_clone_hosts: bool = False
    allow_loopback_clone_hosts: bool = False
    trust_proxy_headers: bool = False
    readyz_probe_timeout_seconds: float = Field(default=DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS, ge=0.1)
    readyz_embed_timeout_seconds: float = Field(default=DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS, ge=0.05)
    max_body_bytes: int = Field(default=DEFAULT_MAX_BODY_BYTES, ge=1)
    max_webhook_bytes: int = Field(default=DEFAULT_MAX_WEBHOOK_BYTES, ge=1)
    max_bulk_body_bytes: int = Field(default=DEFAULT_MAX_BULK_BODY_BYTES, ge=1)
    max_bulk_repos: int = Field(default=DEFAULT_MAX_BULK_REPOS, ge=1)
    log_level: str = "INFO"

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("database_url must not be empty.")
        return cleaned

    @field_validator(
        "embed_proxy_timeout_seconds",
        "embed_health_timeout_seconds",
        "readyz_probe_timeout_seconds",
        "readyz_embed_timeout_seconds",
    )
    @classmethod
    def _validate_finite_float(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Timeout value must be a finite number.")
        return value


def load_api_index_settings_from_env(env: Mapping[str, str] | None = None) -> ApiIndexSettings:
    """Parse and validate canonical api-index environment variables, failing closed if DATABASE_URL is unset."""
    source = os.environ if env is None else env
    database_url = source.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("Required environment variable 'DATABASE_URL' is not set.")

    raw_embed_timeout = source.get("EMBED_PROXY_TIMEOUT_SECONDS")
    if raw_embed_timeout is None or not raw_embed_timeout.strip():
        raw_embed_timeout = source.get("EMBED_REQUEST_TIMEOUT_SECONDS")

    admin_token = source.get("ADMIN_API_TOKEN", "").strip() or None
    portal_signing_secret = source.get("PORTAL_SIGNING_SECRET", "").strip() or None
    portal_ticket_ttl_seconds = _parse_bounded_int_env(
        source.get("PORTAL_TICKET_TTL_SECONDS"),
        default=DEFAULT_PORTAL_TICKET_TTL_SECONDS,
        minimum=60,
        maximum=86_400,
    )
    embed_url = source.get("EMBED_SERVICE_URL", "").strip() or None
    embed_token = source.get("EMBED_INTERNAL_TOKEN", "").strip() or None
    log_level = source.get("LOG_LEVEL", "").strip().upper() or "INFO"

    return ApiIndexSettings(
        database_url=database_url,
        admin_api_token=admin_token,
        portal_signing_secret=portal_signing_secret,
        portal_ticket_ttl_seconds=portal_ticket_ttl_seconds,
        embed_service_url=embed_url,
        embed_internal_token=embed_token,
        embed_proxy_timeout_seconds=parse_positive_float_env(
            raw_embed_timeout,
            default=DEFAULT_EMBED_PROXY_TIMEOUT_SECONDS,
            minimum=1.0,
        ),
        embed_health_timeout_seconds=parse_positive_float_env(
            source.get("EMBED_HEALTH_TIMEOUT_SECONDS"),
            default=DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS,
            minimum=0.5,
        ),
        allowed_secret_envs=parse_allowed_secret_envs(source.get("ALLOWED_SECRET_ENVS")),
        allowed_secret_file_dirs=parse_allowed_secret_file_dirs(source.get("ALLOWED_SECRET_FILE_DIRS")),
        allow_private_clone_hosts=parse_bool_env(source.get("API_INDEX_ALLOW_PRIVATE_CLONE_HOSTS"), default=False),
        allow_loopback_clone_hosts=parse_bool_env(source.get("API_INDEX_ALLOW_LOOPBACK_CLONE_HOSTS"), default=False),
        trust_proxy_headers=parse_bool_env(source.get("API_INDEX_TRUST_PROXY_HEADERS"), default=False),
        readyz_probe_timeout_seconds=parse_positive_float_env(
            source.get("API_INDEX_READYZ_PROBE_TIMEOUT_SECONDS"),
            default=DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS,
            minimum=0.1,
        ),
        readyz_embed_timeout_seconds=parse_positive_float_env(
            source.get("API_INDEX_READYZ_EMBED_TIMEOUT_SECONDS"),
            default=DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS,
            minimum=0.05,
        ),
        log_level=log_level,
    )


__all__ = [
    "DEFAULT_EMBED_HEALTH_TIMEOUT_SECONDS",
    "DEFAULT_EMBED_PROXY_TIMEOUT_SECONDS",
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_MAX_BULK_BODY_BYTES",
    "DEFAULT_MAX_BULK_REPOS",
    "DEFAULT_MAX_WEBHOOK_BYTES",
    "DEFAULT_PORTAL_TICKET_TTL_SECONDS",
    "DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS",
    "DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS",
    "ApiIndexSettings",
    "load_api_index_settings_from_env",
    "parse_bool_env",
    "parse_positive_float_env",
]
