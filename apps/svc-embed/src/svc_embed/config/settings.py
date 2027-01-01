"""Typed Pydantic v2 environment configuration loader for the DB-free svc-embed service."""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

SERVICE_NAME = "eidos-factory-svc-embed"
INTERNAL_TOKEN_ENV = "EMBED_INTERNAL_TOKEN"

DEFAULT_EMBED_WORKERS = 2
DEFAULT_MAX_QUEUE_DEPTH = 32
DEFAULT_MAX_EMBED_BATCH_SIZE = 16
DEFAULT_MAX_EMBED_TEXT_CHARS = 16_384
DEFAULT_STARTUP_TIMEOUT_SECONDS = 120.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0
DEFAULT_MODEL_SYNC_RETRY_SECONDS = 5.0
DEFAULT_MAX_EMBED_BODY_BYTES = 256 * 1024  # 256 KiB
DEFAULT_MODEL_DIR = "/models"
DEFAULT_SEMANTIC_VARIANT = "quantized"
DEFAULT_EIDOS_BINARY = "eidos"
DEFAULT_LOG_LEVEL = "INFO"


class SvcEmbedSettings(BaseModel):
    """Validated Pydantic v2 runtime configuration for svc-embed (PostgreSQL-free)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    internal_token: str = ""
    enabled: bool = True
    num_workers: int = Field(default=DEFAULT_EMBED_WORKERS, ge=1)
    max_queue_depth: int = Field(default=DEFAULT_MAX_QUEUE_DEPTH, ge=0)
    startup_timeout_seconds: float = Field(default=DEFAULT_STARTUP_TIMEOUT_SECONDS, gt=0)
    request_timeout_seconds: float = Field(default=DEFAULT_REQUEST_TIMEOUT_SECONDS, gt=0)
    model_sync_retry_seconds: float = Field(default=DEFAULT_MODEL_SYNC_RETRY_SECONDS, gt=0)
    model_dir: Path | None = Path(DEFAULT_MODEL_DIR)
    variant: str | None = DEFAULT_SEMANTIC_VARIANT
    eidos_binary: str = DEFAULT_EIDOS_BINARY
    model_s3_prefix: str | None = None
    log_level: str = DEFAULT_LOG_LEVEL
    max_batch_size: int = Field(default=DEFAULT_MAX_EMBED_BATCH_SIZE, ge=1)
    max_text_chars: int = Field(default=DEFAULT_MAX_EMBED_TEXT_CHARS, ge=1)
    max_body_bytes: int = Field(default=DEFAULT_MAX_EMBED_BODY_BYTES, ge=1)

    @field_validator("startup_timeout_seconds", "request_timeout_seconds", "model_sync_retry_seconds")
    @classmethod
    def _validate_finite_positive_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Timeout value must be a finite positive number.")
        return value


def _parse_bool_env(raw: str | None, *, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_int_env(raw: str | None, *, default: int, minimum: int, name: str) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable '{name}' must be an integer, got {raw!r}.") from exc
    if value < minimum:
        raise ValueError(f"Environment variable '{name}' must be >= {minimum}, got {value}.")
    return value


def _parse_float_env(raw: str | None, *, default: float, name: str) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable '{name}' must be a finite positive number, got {raw!r}.") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"Environment variable '{name}' must be a finite positive number, got {value}.")
    return value


def load_svc_embed_settings(env: Mapping[str, str] | None = None) -> SvcEmbedSettings:
    """Parse canonical svc-embed environment variables into validated SvcEmbedSettings."""
    source = os.environ if env is None else env
    internal_token = source.get(INTERNAL_TOKEN_ENV, "").strip()
    enabled = _parse_bool_env(source.get("EMBED_ENABLED"), default=True)
    num_workers = _parse_int_env(
        source.get("EMBED_WORKERS"),
        default=DEFAULT_EMBED_WORKERS,
        minimum=1,
        name="EMBED_WORKERS",
    )
    max_queue_depth = _parse_int_env(
        source.get("EMBED_MAX_QUEUE_DEPTH"),
        default=DEFAULT_MAX_QUEUE_DEPTH,
        minimum=0,
        name="EMBED_MAX_QUEUE_DEPTH",
    )
    startup_timeout = _parse_float_env(
        source.get("EMBED_STARTUP_TIMEOUT_SECONDS"),
        default=DEFAULT_STARTUP_TIMEOUT_SECONDS,
        name="EMBED_STARTUP_TIMEOUT_SECONDS",
    )
    request_timeout = _parse_float_env(
        source.get("EMBED_REQUEST_TIMEOUT_SECONDS"),
        default=DEFAULT_REQUEST_TIMEOUT_SECONDS,
        name="EMBED_REQUEST_TIMEOUT_SECONDS",
    )
    model_sync_retry = _parse_float_env(
        source.get("EMBED_MODEL_SYNC_RETRY_SECONDS"),
        default=DEFAULT_MODEL_SYNC_RETRY_SECONDS,
        name="EMBED_MODEL_SYNC_RETRY_SECONDS",
    )
    raw_model_dir = source.get("EIDOS_SEMANTIC_MODEL_DIR")
    model_dir_str = raw_model_dir.strip() if raw_model_dir is not None else DEFAULT_MODEL_DIR
    model_dir = Path(model_dir_str) if model_dir_str else None

    variant = source.get("EIDOS_SEMANTIC_VARIANT", DEFAULT_SEMANTIC_VARIANT).strip() or None
    eidos_binary = source.get("EIDOS_BINARY", DEFAULT_EIDOS_BINARY).strip() or DEFAULT_EIDOS_BINARY
    model_s3_prefix = source.get("EMBED_MODEL_S3_PREFIX", "").strip() or None
    log_level = source.get("LOG_LEVEL", DEFAULT_LOG_LEVEL).strip() or DEFAULT_LOG_LEVEL

    return SvcEmbedSettings(
        internal_token=internal_token,
        enabled=enabled,
        num_workers=num_workers,
        max_queue_depth=max_queue_depth,
        startup_timeout_seconds=startup_timeout,
        request_timeout_seconds=request_timeout,
        model_sync_retry_seconds=model_sync_retry,
        model_dir=model_dir,
        variant=variant,
        eidos_binary=eidos_binary,
        model_s3_prefix=model_s3_prefix,
        log_level=log_level,
    )


__all__ = [
    "DEFAULT_EIDOS_BINARY",
    "DEFAULT_EMBED_WORKERS",
    "DEFAULT_LOG_LEVEL",
    "DEFAULT_MAX_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_EMBED_BODY_BYTES",
    "DEFAULT_MAX_EMBED_TEXT_CHARS",
    "DEFAULT_MAX_QUEUE_DEPTH",
    "DEFAULT_MODEL_DIR",
    "DEFAULT_MODEL_SYNC_RETRY_SECONDS",
    "DEFAULT_REQUEST_TIMEOUT_SECONDS",
    "DEFAULT_SEMANTIC_VARIANT",
    "DEFAULT_STARTUP_TIMEOUT_SECONDS",
    "INTERNAL_TOKEN_ENV",
    "SERVICE_NAME",
    "SvcEmbedSettings",
    "load_svc_embed_settings",
]
