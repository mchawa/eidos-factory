"""Shared Eidos index-service types, errors, and blast-radius protocol."""

from __future__ import annotations

from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

ContextTier = Literal["anchor", "guardrails", "deep"]
BlastConfidence = Literal["observed", "derived", "inferred"]


def validate_index_service_url(raw_url: str) -> str:
    """Validate an index-service HTTP(S) base URL, rejecting credentials, query/fragment, quotes, whitespace, and bad ports."""
    cleaned = raw_url.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("index_service_url must be a non-empty http:// or https:// URL without whitespace.")
    if any(ch in cleaned for ch in ('"', "'", "\\", "?", "#")):
        raise ValueError("index_service_url must not contain quotes, backslashes, query parameters, or fragments.")
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid index_service_url: {exc}") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("index_service_url must be a valid http:// or https:// URL with a host.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("index_service_url must not contain embedded credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("index_service_url must not contain query parameters or fragments.")
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("index_service_url port must be between 1 and 65535.")
    return cleaned.rstrip("/")


class IndexServiceError(RuntimeError):
    """Raised when a read-only Eidos index query fails or receives unsafe input."""

    def __init__(self, message: str, *, status_code: int = 400, public_message: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.public_message = public_message or message


class IndexBlastRadiusProtocol(Protocol):
    """Minimal async protocol for querying k-hop Eidos blast-radius dependents."""

    async def aget_blast_radius(self, target: str, *, depth: int = 2) -> dict[str, Any]: ...
