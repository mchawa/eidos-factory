"""Typed Pydantic v2 environment configuration loader for the DB-free svc-embed service."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SERVICE_NAME = "eidos-factory-svc-embed"
INTERNAL_TOKEN_ENV = "EMBED_INTERNAL_TOKEN"

EmbedBackendType = Literal["harrier", "openai_compat"]
UpstreamEncodingFormat = Literal["float", "base64", "none"]

DEFAULT_EMBED_BACKEND: EmbedBackendType = "harrier"
DEFAULT_EMBED_WORKERS = 2
DEFAULT_MAX_QUEUE_DEPTH = 32
DEFAULT_MAX_EMBED_BATCH_SIZE = 16
DEFAULT_MAX_EMBED_TEXT_CHARS = 16_384
DEFAULT_STARTUP_TIMEOUT_SECONDS = 120.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0
DEFAULT_MODEL_SYNC_RETRY_SECONDS = 5.0
DEFAULT_MODEL_SYNC_RETRY_MAX_SECONDS = 60.0
DEFAULT_SEED_STORAGE_WAIT_SECONDS = 120.0
DEFAULT_MAX_EMBED_BODY_BYTES = 256 * 1024  # 256 KiB
DEFAULT_MODEL_DIR = "/models"
DEFAULT_SEMANTIC_VARIANT = "quantized"
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_UPSTREAM_API_KEY_HEADER = "Authorization"
DEFAULT_UPSTREAM_ENCODING_FORMAT: UpstreamEncodingFormat = "float"

_VALID_BACKENDS: frozenset[str] = frozenset({"harrier", "openai_compat"})
_VALID_ENCODING_FORMATS: frozenset[str] = frozenset({"float", "base64", "none"})
_HEADER_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_FORBIDDEN_API_KEY_HEADERS: frozenset[str] = frozenset(
    {
        "accept",
        "accept-encoding",
        "connection",
        "content-length",
        "content-type",
        "host",
        "transfer-encoding",
    }
)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F or (0x80 <= ord(ch) <= 0x9F) for ch in value)


def _validate_embed_backend(raw: Any) -> EmbedBackendType:
    if not isinstance(raw, str):
        raise ValueError("EMBED_BACKEND must be a string ('harrier' or 'openai_compat').")
    normalized = raw.strip().lower()
    if normalized not in _VALID_BACKENDS:
        raise ValueError(f"Unsupported EMBED_BACKEND {raw!r}; expected 'harrier' or 'openai_compat'.")
    if normalized == "openai_compat":
        return "openai_compat"
    return "harrier"


def _validate_upstream_encoding_format(raw: Any) -> UpstreamEncodingFormat:
    if not isinstance(raw, str):
        raise ValueError("EMBED_UPSTREAM_ENCODING_FORMAT must be a string ('float', 'base64', or 'none').")
    normalized = raw.strip().lower()
    if normalized not in _VALID_ENCODING_FORMATS:
        raise ValueError(f"Unsupported EMBED_UPSTREAM_ENCODING_FORMAT {raw!r}; expected 'float', 'base64', or 'none'.")
    if normalized == "base64":
        return "base64"
    if normalized == "none":
        return "none"
    return "float"


def _validate_upstream_url(raw_url: str) -> str:
    """Validate an HTTP(S) upstream embedding URL allowing query params while blocking SSRF/injection vectors."""
    if not isinstance(raw_url, str) or not raw_url:
        raise ValueError("EMBED_UPSTREAM_URL must be a non-empty http:// or https:// URL.")
    if _has_control_chars(raw_url):
        raise ValueError("EMBED_UPSTREAM_URL must not contain control characters.")
    if any(ch.isspace() for ch in raw_url):
        raise ValueError("EMBED_UPSTREAM_URL must not contain whitespace.")
    if "#" in raw_url:
        raise ValueError("EMBED_UPSTREAM_URL must not contain '#' fragments.")
    if "\\" in raw_url:
        raise ValueError("EMBED_UPSTREAM_URL must not contain backslashes.")

    try:
        parsed = urlsplit(raw_url)
    except ValueError as exc:
        raise ValueError(f"EMBED_UPSTREAM_URL is not a valid URL: {raw_url!r}.") from exc
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"EMBED_UPSTREAM_URL must use http:// or https:// with a valid host: {raw_url!r}.")
    if parsed.fragment:
        raise ValueError("EMBED_UPSTREAM_URL must not contain '#' fragments.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("EMBED_UPSTREAM_URL must not embed credentials.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"EMBED_UPSTREAM_URL has an invalid port: {raw_url!r}.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"EMBED_UPSTREAM_URL port out of range: {port}.")
    return raw_url


def _validate_upstream_model(raw_model: str | None) -> str | None:
    if raw_model is None:
        return None
    if not isinstance(raw_model, str):
        raise ValueError("EMBED_UPSTREAM_MODEL must be a string.")
    if _has_control_chars(raw_model):
        raise ValueError("EMBED_UPSTREAM_MODEL must not contain control characters.")
    cleaned = raw_model.strip()
    return cleaned or None


def _validate_upstream_api_key(raw_key: str) -> str:
    if not isinstance(raw_key, str):
        raise ValueError("EMBED_UPSTREAM_API_KEY must be a string.")
    if not raw_key:
        return ""
    if any(not (0x21 <= ord(ch) <= 0x7E) for ch in raw_key):
        raise ValueError(
            "EMBED_UPSTREAM_API_KEY must contain only printable ASCII characters (0x21-0x7E) "
            "without whitespace or control characters."
        )
    return raw_key


def _validate_upstream_api_key_header(raw_header: str) -> str:
    if not isinstance(raw_header, str):
        raise ValueError("EMBED_UPSTREAM_API_KEY_HEADER must be a string.")
    if not raw_header or not _HEADER_TOKEN_RE.fullmatch(raw_header):
        raise ValueError("EMBED_UPSTREAM_API_KEY_HEADER must be a valid HTTP header token.")
    if raw_header.lower() in _FORBIDDEN_API_KEY_HEADERS:
        raise ValueError(f"EMBED_UPSTREAM_API_KEY_HEADER cannot override protocol header {raw_header!r}.")
    return raw_header


class SvcEmbedSettings(BaseModel):
    """Validated Pydantic v2 runtime configuration for svc-embed (PostgreSQL-free)."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    internal_token: str = Field(default="", repr=False)
    enabled: bool = True
    backend: EmbedBackendType = DEFAULT_EMBED_BACKEND
    num_workers: int = Field(default=DEFAULT_EMBED_WORKERS, ge=1)
    onnx_intra_op_threads: int | None = Field(default=None, ge=1)
    max_queue_depth: int = Field(default=DEFAULT_MAX_QUEUE_DEPTH, ge=0)
    startup_timeout_seconds: float = Field(default=DEFAULT_STARTUP_TIMEOUT_SECONDS, gt=0)
    request_timeout_seconds: float = Field(default=DEFAULT_REQUEST_TIMEOUT_SECONDS, gt=0)
    model_sync_retry_seconds: float = Field(default=DEFAULT_MODEL_SYNC_RETRY_SECONDS, gt=0)
    seed_storage_wait_seconds: float = Field(default=DEFAULT_SEED_STORAGE_WAIT_SECONDS, ge=0)
    model_dir: Path | None = Path(DEFAULT_MODEL_DIR)
    variant: str | None = DEFAULT_SEMANTIC_VARIANT
    model_s3_prefix: str | None = None
    log_level: str = DEFAULT_LOG_LEVEL
    max_batch_size: int = Field(default=DEFAULT_MAX_EMBED_BATCH_SIZE, ge=1)
    max_text_chars: int = Field(default=DEFAULT_MAX_EMBED_TEXT_CHARS, ge=1)
    max_body_bytes: int = Field(default=DEFAULT_MAX_EMBED_BODY_BYTES, ge=1)
    upstream_url: str | None = None
    upstream_model: str | None = None
    upstream_api_key: str = Field(default="", repr=False)
    upstream_api_key_header: str = DEFAULT_UPSTREAM_API_KEY_HEADER
    upstream_dimensions: int | None = Field(default=None, ge=1)
    upstream_encoding_format: UpstreamEncodingFormat = DEFAULT_UPSTREAM_ENCODING_FORMAT
    query_prefix: str = ""
    doc_prefix: str = ""
    upstream_max_concurrency: int = Field(default=DEFAULT_EMBED_WORKERS, ge=1)

    @model_validator(mode="before")
    @classmethod
    def _default_upstream_max_concurrency(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("upstream_max_concurrency") is None:
            raw_workers = data.get("num_workers", DEFAULT_EMBED_WORKERS)
            if isinstance(raw_workers, int) and not isinstance(raw_workers, bool) and raw_workers >= 1:
                out = dict(data)
                out["upstream_max_concurrency"] = raw_workers
                return out
            out = dict(data)
            out["upstream_max_concurrency"] = DEFAULT_EMBED_WORKERS
            return out
        return data

    @field_validator("backend", mode="before")
    @classmethod
    def _normalize_backend(cls, value: Any) -> EmbedBackendType:
        return _validate_embed_backend(value)

    @field_validator("upstream_encoding_format", mode="before")
    @classmethod
    def _normalize_encoding_format(cls, value: Any) -> UpstreamEncodingFormat:
        return _validate_upstream_encoding_format(value)

    @field_validator("onnx_intra_op_threads", "upstream_dimensions", "upstream_max_concurrency", mode="before")
    @classmethod
    def _reject_bool_for_int_fields(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Integer configuration field must not be a boolean.")
        return value

    @field_validator("seed_storage_wait_seconds", mode="before")
    @classmethod
    def _reject_bool_for_non_negative_float(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("seed_storage_wait_seconds must not be a boolean.")
        return value

    @field_validator("upstream_url")
    @classmethod
    def _validate_url_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_upstream_url(value)

    @field_validator("upstream_model")
    @classmethod
    def _validate_model_field(cls, value: str | None) -> str | None:
        return _validate_upstream_model(value)

    @field_validator("upstream_api_key")
    @classmethod
    def _validate_api_key_field(cls, value: str) -> str:
        return _validate_upstream_api_key(value)

    @field_validator("upstream_api_key_header")
    @classmethod
    def _validate_api_key_header_field(cls, value: str) -> str:
        return _validate_upstream_api_key_header(value)

    @field_validator("startup_timeout_seconds", "request_timeout_seconds", "model_sync_retry_seconds")
    @classmethod
    def _validate_finite_positive_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Timeout value must be a finite positive number.")
        return value

    @field_validator("seed_storage_wait_seconds")
    @classmethod
    def _validate_finite_non_negative_timeout(cls, value: float) -> float:
        if not math.isfinite(value) or value < 0:
            raise ValueError("seed_storage_wait_seconds must be a finite non-negative number.")
        return value

    @model_validator(mode="after")
    def _validate_backend_requirements(self) -> SvcEmbedSettings:
        if self.enabled and self.backend == "openai_compat":
            if not self.upstream_url:
                raise ValueError(
                    "EMBED_UPSTREAM_URL is required when EMBED_BACKEND=openai_compat and EMBED_ENABLED=true."
                )
            if not self.upstream_model:
                raise ValueError(
                    "EMBED_UPSTREAM_MODEL is required when EMBED_BACKEND=openai_compat and EMBED_ENABLED=true."
                )
        return self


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


def _parse_optional_int_env(raw: str | None, *, minimum: int, name: str) -> int | None:
    if raw is None or not raw.strip():
        return None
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


def _parse_non_negative_float_env(raw: str | None, *, default: float, name: str) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Environment variable '{name}' must be a finite non-negative number, got {raw!r}.") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"Environment variable '{name}' must be a finite non-negative number, got {value}.")
    return value


def load_svc_embed_settings(env: Mapping[str, str] | None = None) -> SvcEmbedSettings:
    """Parse canonical svc-embed environment variables into validated SvcEmbedSettings."""
    source = os.environ if env is None else env
    internal_token = source.get(INTERNAL_TOKEN_ENV, "").strip()
    enabled = _parse_bool_env(source.get("EMBED_ENABLED"), default=True)

    raw_backend = source.get("EMBED_BACKEND")
    backend: EmbedBackendType = (
        DEFAULT_EMBED_BACKEND
        if raw_backend is None or not raw_backend.strip()
        else _validate_embed_backend(raw_backend)
    )

    num_workers = _parse_int_env(
        source.get("EMBED_WORKERS"),
        default=DEFAULT_EMBED_WORKERS,
        minimum=1,
        name="EMBED_WORKERS",
    )
    onnx_intra_op_threads = _parse_optional_int_env(
        source.get("EMBED_ONNX_INTRA_OP_THREADS"),
        minimum=1,
        name="EMBED_ONNX_INTRA_OP_THREADS",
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
    seed_storage_wait = _parse_non_negative_float_env(
        source.get("EMBED_SEED_STORAGE_WAIT_SECONDS"),
        default=DEFAULT_SEED_STORAGE_WAIT_SECONDS,
        name="EMBED_SEED_STORAGE_WAIT_SECONDS",
    )
    raw_model_dir = source.get("EIDOS_SEMANTIC_MODEL_DIR")
    model_dir_str = raw_model_dir.strip() if raw_model_dir is not None else DEFAULT_MODEL_DIR
    model_dir = Path(model_dir_str) if model_dir_str else None

    variant = source.get("EIDOS_SEMANTIC_VARIANT", DEFAULT_SEMANTIC_VARIANT).strip() or None
    model_s3_prefix = source.get("EMBED_MODEL_S3_PREFIX", "").strip() or None
    log_level = source.get("LOG_LEVEL", DEFAULT_LOG_LEVEL).strip() or DEFAULT_LOG_LEVEL

    raw_upstream_url = source.get("EMBED_UPSTREAM_URL")
    upstream_url = None if raw_upstream_url is None or raw_upstream_url == "" else raw_upstream_url

    raw_upstream_model = source.get("EMBED_UPSTREAM_MODEL")
    upstream_model = _validate_upstream_model(raw_upstream_model)

    upstream_api_key = source.get("EMBED_UPSTREAM_API_KEY", "")

    raw_api_key_header = source.get("EMBED_UPSTREAM_API_KEY_HEADER")
    upstream_api_key_header = (
        DEFAULT_UPSTREAM_API_KEY_HEADER
        if raw_api_key_header is None or raw_api_key_header == ""
        else raw_api_key_header
    )

    upstream_dimensions = _parse_optional_int_env(
        source.get("EMBED_UPSTREAM_DIMENSIONS"),
        minimum=1,
        name="EMBED_UPSTREAM_DIMENSIONS",
    )

    raw_encoding_format = source.get("EMBED_UPSTREAM_ENCODING_FORMAT")
    upstream_encoding_format: UpstreamEncodingFormat = (
        DEFAULT_UPSTREAM_ENCODING_FORMAT
        if raw_encoding_format is None or not raw_encoding_format.strip()
        else _validate_upstream_encoding_format(raw_encoding_format)
    )

    # Raw prefixes: NEVER strip trailing whitespace (e.g. "query: " or "Instruct: ...\nQuery: ").
    query_prefix = source.get("EMBED_QUERY_PREFIX", "")
    doc_prefix = source.get("EMBED_DOC_PREFIX", "")

    upstream_max_concurrency = _parse_int_env(
        source.get("EMBED_UPSTREAM_MAX_CONCURRENCY"),
        default=num_workers,
        minimum=1,
        name="EMBED_UPSTREAM_MAX_CONCURRENCY",
    )

    return SvcEmbedSettings(
        internal_token=internal_token,
        enabled=enabled,
        backend=backend,
        num_workers=num_workers,
        onnx_intra_op_threads=onnx_intra_op_threads,
        max_queue_depth=max_queue_depth,
        startup_timeout_seconds=startup_timeout,
        request_timeout_seconds=request_timeout,
        model_sync_retry_seconds=model_sync_retry,
        seed_storage_wait_seconds=seed_storage_wait,
        model_dir=model_dir,
        variant=variant,
        model_s3_prefix=model_s3_prefix,
        log_level=log_level,
        upstream_url=upstream_url,
        upstream_model=upstream_model,
        upstream_api_key=upstream_api_key,
        upstream_api_key_header=upstream_api_key_header,
        upstream_dimensions=upstream_dimensions,
        upstream_encoding_format=upstream_encoding_format,
        query_prefix=query_prefix,
        doc_prefix=doc_prefix,
        upstream_max_concurrency=upstream_max_concurrency,
    )


__all__ = [
    "DEFAULT_EMBED_BACKEND",
    "DEFAULT_EMBED_WORKERS",
    "DEFAULT_LOG_LEVEL",
    "DEFAULT_MAX_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_EMBED_BODY_BYTES",
    "DEFAULT_MAX_EMBED_TEXT_CHARS",
    "DEFAULT_MAX_QUEUE_DEPTH",
    "DEFAULT_MODEL_DIR",
    "DEFAULT_MODEL_SYNC_RETRY_MAX_SECONDS",
    "DEFAULT_MODEL_SYNC_RETRY_SECONDS",
    "DEFAULT_REQUEST_TIMEOUT_SECONDS",
    "DEFAULT_SEED_STORAGE_WAIT_SECONDS",
    "DEFAULT_SEMANTIC_VARIANT",
    "DEFAULT_STARTUP_TIMEOUT_SECONDS",
    "DEFAULT_UPSTREAM_API_KEY_HEADER",
    "DEFAULT_UPSTREAM_ENCODING_FORMAT",
    "INTERNAL_TOKEN_ENV",
    "SERVICE_NAME",
    "EmbedBackendType",
    "SvcEmbedSettings",
    "UpstreamEncodingFormat",
    "load_svc_embed_settings",
]
