"""Structured orjson JSON-line logging configuration for stateless Eidos Factory services."""

from __future__ import annotations

import logging
import math
import os
import sys
from datetime import UTC, datetime
from typing import Any, TextIO

import orjson

_STANDARD_RECORD_ATTRS: frozenset[str] = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "message",
        "asctime",
        "taskName",
    }
)


_RESERVED_LOG_FIELDS: frozenset[str] = frozenset(
    {
        "timestamp",
        "level",
        "logger",
        "message",
        "service",
        "exception",
    }
)

_QUIET_THIRD_PARTY_LOGGERS: tuple[str, ...] = ("httpx", "httpcore")


def _sanitize_str(value: str) -> str:
    """Replace lone UTF-16 surrogates so orjson UTF-8 serialization never raises."""
    if value.isascii():
        return value
    return value.encode("utf-8", errors="replace").decode("utf-8")


def _sanitize_json_value(value: Any) -> Any:
    """Ensure extra structured values serialize safely with orjson (no NaN/Inf silent nulls, surrogates, or non-str keys)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _sanitize_str(value)
    if isinstance(value, int):
        # orjson rejects >64-bit signed ints; stringify oversized ints safely.
        if -(2**63) <= value <= (2**63 - 1):
            return value
        return str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {_sanitize_str(str(k)): _sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_value(item) for item in value]
    return _sanitize_str(str(value))


class JsonLogFormatter(logging.Formatter):
    """Formats LogRecord entries as compact UTF-8 JSON lines using orjson."""

    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = _sanitize_str(service)

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).isoformat()
        payload: dict[str, Any] = {
            "timestamp": ts,
            "level": _sanitize_str(record.levelname),
            "service": self._service,
            "logger": _sanitize_str(record.name),
            "message": _sanitize_str(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            key_str = _sanitize_str(str(key))
            if (
                key not in _STANDARD_RECORD_ATTRS
                and key_str not in _RESERVED_LOG_FIELDS
                and not key_str.startswith("_")
            ):
                payload[key_str] = _sanitize_json_value(value)
        if record.exc_info:
            payload["exception"] = _sanitize_str(self.formatException(record.exc_info))
        return orjson.dumps(payload).decode("utf-8")


def _resolve_log_level(level: str | int | None) -> int:
    if isinstance(level, int):
        return level
    raw = (level if level is not None else os.environ.get("LOG_LEVEL", "INFO")).strip().upper()
    resolved = getattr(logging, raw, None)
    if isinstance(resolved, int):
        return resolved
    return logging.INFO


def configure_json_logging(
    service: str,
    *,
    level: str | int | None = None,
    stream: TextIO | None = None,
) -> logging.Logger:
    """Configure root structured JSON logging for a service and return its named logger."""
    resolved_level = _resolve_log_level(level)
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonLogFormatter(service))

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(resolved_level)
    root.addHandler(handler)

    svc_logger = logging.getLogger(service)
    svc_logger.setLevel(resolved_level)

    noisy_level = max(resolved_level, logging.WARNING)
    for noisy_name in _QUIET_THIRD_PARTY_LOGGERS:
        logging.getLogger(noisy_name).setLevel(noisy_level)
    return svc_logger


__all__ = ["JsonLogFormatter", "configure_json_logging"]
