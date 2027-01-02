"""Stateless HMAC-signed portal tickets, raw-path traversal checks, allowlisted MIME types, and CSP sandbox headers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import orjson
from fastapi import Request

from factory_core.db.types import RepoRecord, ServerSettingsRecord
from factory_core.storage import (
    PORTAL_CONTENT_TYPES,
    StorageError,
    is_immutable_portal_asset,
    portal_object_prefix,
    validate_portal_asset_path,
    validate_portal_prefix,
)

_logger = logging.getLogger(__name__)

_TICKET_VERSION = "v1"
_TICKET_MAX_LEN = 2048
_TICKET_SUBKEY_INFO = b"eidos-factory-portal-ticket-v1"
_B64URL_RE = re.compile(r"\A[A-Za-z0-9_-]+\Z")
_SAFE_ORIGIN_RE = re.compile(r"\Ahttps?://[A-Za-z0-9.\[\]:-]{1,255}\Z")
_SAFE_HOST_RE = re.compile(r"\A[A-Za-z0-9.\[\]:-]{1,255}\Z")
_PORTAL_TICKET_PATH_RE = re.compile(r"(/v1/portal/)([^/?#\s\"']+)")
_MAX_TICKET_TTL_SECONDS = 86_400
_MIN_TICKET_TTL_SECONDS = 60


class PortalTicketError(RuntimeError):
    """Raised when a portal capability ticket is invalid, malformed, tampered, or expired."""


class PortalTicketConfigurationError(PortalTicketError):
    """Raised when neither PORTAL_SIGNING_SECRET nor ADMIN_API_TOKEN is configured for ticket signing."""


@dataclass(frozen=True, slots=True)
class PortalTicket:
    """Verified stateless capability strictly scoped to a single repo portal prefix and expiry."""

    repo_id: int
    portal_prefix: str
    commit_sha: str
    expires_at: int


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode_strict(encoded: str) -> bytes:
    if not encoded or not _B64URL_RE.fullmatch(encoded):
        raise PortalTicketError("Malformed portal ticket encoding.")
    padding = "=" * ((4 - len(encoded) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(encoded + padding)
    except ValueError as exc:
        raise PortalTicketError("Malformed portal ticket payload.") from exc


class PortalTicketSigner:
    """Signs and verifies short-lived HMAC-SHA256 portal viewing tickets (zero API tokens in URLs)."""

    def __init__(
        self,
        *,
        signing_secret: str | None = None,
        fallback_secret: str | None = None,
        default_ttl_seconds: int = 3600,
    ) -> None:
        cleaned_primary = (signing_secret or "").strip()
        cleaned_fallback = (fallback_secret or "").strip()
        self._key: bytes | None = None
        if cleaned_primary:
            self._key = hmac.new(cleaned_primary.encode("utf-8"), _TICKET_SUBKEY_INFO, hashlib.sha256).digest()
        elif cleaned_fallback:
            self._key = hmac.new(cleaned_fallback.encode("utf-8"), _TICKET_SUBKEY_INFO, hashlib.sha256).digest()
        else:
            _logger.warning(
                "PORTAL_SIGNING_SECRET and ADMIN_API_TOKEN are both unset; refusing "
                "ephemeral per-process portal signing key fallback; portal ticket minting is disabled (HTTP 503) "
                "to prevent multi-replica signing divergence."
            )
        self._default_ttl_seconds = max(_MIN_TICKET_TTL_SECONDS, min(_MAX_TICKET_TTL_SECONDS, int(default_ttl_seconds)))

    @property
    def is_configured(self) -> bool:
        """Return True when a deterministic signing secret (PORTAL_SIGNING_SECRET or ADMIN_API_TOKEN) is active."""
        return self._key is not None

    def sign(
        self,
        *,
        repo_id: int,
        commit_sha: str,
        portal_prefix: str | None = None,
        ttl_seconds: int | None = None,
        now_unix: int | None = None,
        max_expires_at: datetime | None = None,
    ) -> tuple[str, datetime]:
        """Mint a signed capability ticket returning ``(ticket_string, expires_at_utc)``."""
        if self._key is None:
            raise PortalTicketConfigurationError(
                "Portal ticket signing is not configured; set PORTAL_SIGNING_SECRET or ADMIN_API_TOKEN."
            )
        if portal_prefix is not None:
            prefix = validate_portal_prefix(portal_prefix, repo_id=repo_id, commit_sha=commit_sha)
        else:
            prefix = portal_object_prefix(repo_id=repo_id, commit_sha=commit_sha)
        clean_sha = commit_sha.strip().lower()
        ttl = self._default_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
        ttl = max(_MIN_TICKET_TTL_SECONDS, min(_MAX_TICKET_TTL_SECONDS, ttl))
        now_sec = int(time.time()) if now_unix is None else int(now_unix)
        exp_sec = now_sec + ttl
        if max_expires_at is not None:
            max_utc = (
                max_expires_at.astimezone(UTC)
                if max_expires_at.tzinfo is not None
                else max_expires_at.replace(tzinfo=UTC)
            )
            max_exp_sec = int(max_utc.timestamp())
            if max_exp_sec <= now_sec:
                raise PortalTicketError("Issuing API token has already expired.")
            exp_sec = min(exp_sec, max_exp_sec)
        payload = {"v": 1, "r": int(repo_id), "p": prefix, "s": clean_sha, "e": exp_sec}
        payload_b64 = _b64url_encode(orjson.dumps(payload))
        sig = hmac.new(self._key, f"{_TICKET_VERSION}.{payload_b64}".encode("ascii"), hashlib.sha256).digest()
        token = f"{_TICKET_VERSION}.{payload_b64}.{_b64url_encode(sig)}"
        return token, datetime.fromtimestamp(exp_sec, tz=UTC)

    def verify(self, ticket: str, *, now_unix: int | None = None) -> PortalTicket:
        """Verify ticket signature, structure, expiration, and canonical portal prefix in constant time."""
        if self._key is None:
            raise PortalTicketError("Invalid or expired portal ticket.")
        if not isinstance(ticket, str) or not ticket or len(ticket) > _TICKET_MAX_LEN:
            raise PortalTicketError("Invalid or expired portal ticket.")
        parts = ticket.split(".")
        if len(parts) != 3 or parts[0] != _TICKET_VERSION:
            raise PortalTicketError("Invalid or expired portal ticket.")
        payload_b64, sig_b64 = parts[1], parts[2]
        provided_sig = _b64url_decode_strict(sig_b64)
        expected_sig = hmac.new(self._key, f"{_TICKET_VERSION}.{payload_b64}".encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(provided_sig, expected_sig):
            raise PortalTicketError("Invalid or expired portal ticket.")

        raw_payload = _b64url_decode_strict(payload_b64)
        try:
            data = orjson.loads(raw_payload)
        except orjson.JSONDecodeError as exc:
            raise PortalTicketError("Invalid or expired portal ticket.") from exc
        if not isinstance(data, dict) or data.get("v") != 1:
            raise PortalTicketError("Invalid or expired portal ticket.")

        repo_id = data.get("r")
        portal_prefix = data.get("p")
        commit_sha = data.get("s")
        exp = data.get("e")
        if (
            isinstance(repo_id, bool)
            or not isinstance(repo_id, int)
            or repo_id < 1
            or not isinstance(portal_prefix, str)
            or not isinstance(commit_sha, str)
            or isinstance(exp, bool)
            or not isinstance(exp, int)
        ):
            raise PortalTicketError("Invalid or expired portal ticket.")

        now_sec = int(time.time()) if now_unix is None else int(now_unix)
        if exp <= now_sec:
            raise PortalTicketError("Invalid or expired portal ticket.")

        try:
            canonical_prefix = validate_portal_prefix(portal_prefix, repo_id=repo_id, commit_sha=commit_sha)
        except StorageError as exc:
            raise PortalTicketError("Invalid or expired portal ticket.") from exc
        if portal_prefix != canonical_prefix:
            raise PortalTicketError("Invalid or expired portal ticket.")

        return PortalTicket(
            repo_id=repo_id,
            portal_prefix=canonical_prefix,
            commit_sha=commit_sha.strip().lower(),
            expires_at=exp,
        )


def effective_portal_enabled(repo: RepoRecord, settings: ServerSettingsRecord) -> bool:
    """Resolve effective portal hosting state (per-repo override falls back to global server_settings)."""
    return repo.portal_enabled if repo.portal_enabled is not None else settings.portal_enabled


def check_raw_portal_path(request: Request, *, marker: str = "/portal/") -> str | None:
    """Inspect raw ASGI request path after marker to reject encoded traversal, backslashes, or null bytes."""
    raw_path = request.scope.get("raw_path")
    if isinstance(raw_path, (bytes, bytearray)):
        text = raw_path.decode("latin-1", errors="replace")
    elif isinstance(raw_path, str):
        text = raw_path
    else:
        return None
    idx = text.find(marker)
    if idx < 0:
        return None
    tail = text[idx + len(marker) :]
    if not tail:
        return None
    # Strip leading ticket segment only when checking ticketed /v1/portal/<ticket>/<asset> URLs.
    if marker == "/v1/portal/":
        slash = tail.find("/")
        if slash < 0:
            return None
        tail = tail[slash + 1 :]
        if not tail:
            return None
    lower = tail.lower()
    if (
        "%" in tail
        or "\\" in tail
        or "\x00" in tail
        or "//" in tail
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in tail)
        or any(seg in (".", "..") for seg in tail.split("/"))
        or "%2e" in lower
        or "%5c" in lower
        or "%00" in lower
    ):
        return "Invalid portal asset path."
    return None


def resolve_portal_asset(raw_asset_path: str) -> tuple[str, str]:
    """Normalize an asset path (defaulting empty to index.html) and resolve its allowlisted MIME type.

    Raises ``StorageError`` on traversal/invalid path and ``KeyError`` on disallowed file extensions.
    """
    cleaned = raw_asset_path if raw_asset_path else "index.html"
    rel_path = validate_portal_asset_path(cleaned)
    ext = Path(rel_path).suffix.lower()
    content_type = PORTAL_CONTENT_TYPES.get(ext)
    if content_type is None:
        raise KeyError(f"Unsupported portal asset extension: {ext!r}")
    return rel_path, content_type


def _canonicalize_origin(scheme: str, netloc: str) -> str | None:
    """Validate and canonicalize an HTTP(S) origin string safe for CSP directives."""
    clean_scheme = scheme.strip().lower()
    clean_netloc = netloc.strip()
    if clean_scheme not in ("http", "https") or not clean_netloc or not _SAFE_HOST_RE.fullmatch(clean_netloc):
        return None
    try:
        parsed = urlsplit(f"{clean_scheme}://{clean_netloc}")
        port = parsed.port
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None or not parsed.hostname:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    hostname = parsed.hostname.lower()
    formatted_host = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 443 if clean_scheme == "https" else 80
    if port is not None and port != default_port:
        candidate = f"{clean_scheme}://{formatted_host}:{port}"
    else:
        candidate = f"{clean_scheme}://{formatted_host}"
    return candidate if _SAFE_ORIGIN_RE.fullmatch(candidate) else None


def resolve_safe_origin_from_url(raw_url: str | None) -> str | None:
    """Extract a strictly validated ``http(s)://host[:port]`` CSP origin from a configured URL, or None."""
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return _canonicalize_origin(parsed.scheme, parsed.netloc)


def resolve_safe_request_origin(request: Request, *, trust_proxy_headers: bool = False) -> str | None:
    """Build a strictly validated http(s)://host[:port] origin string safe for CSP directives.

    Only honors ``X-Forwarded-Proto`` / ``X-Forwarded-Host`` when ``trust_proxy_headers=True``,
    failing closed to ``None`` on malformed or injected host headers.
    """
    scheme = request.url.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    netloc = request.url.netloc
    if trust_proxy_headers:
        fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
        if fwd_proto == "https":
            scheme = "https"
        raw_fwd_host = request.headers.get("x-forwarded-host")
        if raw_fwd_host is not None and raw_fwd_host.strip():
            netloc = raw_fwd_host.split(",", 1)[0].strip()
    return _canonicalize_origin(scheme, netloc)


def resolve_portal_csp_origin(
    request: Request,
    *,
    public_api_url: str | None = None,
    trust_proxy_headers: bool = False,
) -> str | None:
    """Resolve the CSP origin for api-index portal HTML, always preferring server_settings.public_api_url first."""
    configured = resolve_safe_origin_from_url(public_api_url)
    if configured is not None:
        return configured
    return resolve_safe_request_origin(request, trust_proxy_headers=trust_proxy_headers)


def redact_portal_ticket_in_text(text: str) -> str:
    """Replace signed bearer ticket segments in ``/v1/portal/<ticket>`` paths while preserving trailing asset paths."""
    if "/v1/portal/" not in text:
        return text
    return _PORTAL_TICKET_PATH_RE.sub(r"\1[REDACTED]", text)


class PortalTicketLogFilter(logging.Filter):
    """Logging filter redacting signed ``/v1/portal/<ticket>`` segments from uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "/v1/portal/" in record.msg:
            record.msg = redact_portal_ticket_in_text(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_portal_ticket_in_text(arg) if isinstance(arg, str) else arg for arg in record.args
            )
        elif isinstance(record.args, Mapping):
            record.args = {
                key: redact_portal_ticket_in_text(val) if isinstance(val, str) else val
                for key, val in record.args.items()
            }
        return True


def install_portal_access_log_filter(logger_name: str = "uvicorn.access") -> logging.Logger:
    """Idempotently attach ``PortalTicketLogFilter`` to ``uvicorn.access`` so signed tickets never hit access logs."""
    target_logger = logging.getLogger(logger_name)
    if not any(isinstance(existing, PortalTicketLogFilter) for existing in target_logger.filters):
        target_logger.addFilter(PortalTicketLogFilter())
    return target_logger


def build_portal_csp(origin: str | None) -> str:
    """Build a strict CSP sandbox header isolating portal HTML from web-console cookies and origin.

    Omits ``allow-same-origin``, ``allow-forms``, ``allow-top-navigation``, and ``allow-popups`` so portal
    scripts always execute inside an opaque ``null`` origin unable to read cookies or attach SameSite=Strict
    session cookies to cross-origin requests.
    """
    if origin and _SAFE_ORIGIN_RE.fullmatch(origin):
        return (
            "sandbox allow-scripts; "
            "default-src 'none'; "
            f"script-src 'unsafe-inline' {origin}; "
            f"style-src 'unsafe-inline' {origin}; "
            f"img-src data: blob: {origin}; "
            f"font-src data: {origin}; "
            f"connect-src {origin}; "
            "object-src 'none'; "
            "base-uri 'none'; "
            "form-action 'none'; "
            "frame-ancestors 'none'"
        )
    return (
        "sandbox allow-scripts; "
        "default-src 'none'; "
        "script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline'; "
        "img-src data: blob:; "
        "font-src data:; "
        "connect-src 'none'; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "form-action 'none'; "
        "frame-ancestors 'none'"
    )


_SVG_PORTAL_CSP = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'"


def build_portal_headers(
    *,
    rel_path: str,
    content_type: str,
    origin: str | None,
    etag: str | None = None,
    content_length: int | None = None,
) -> dict[str, str]:
    """Build hardened security and cache headers for a static Eidos Portal asset response."""
    headers: dict[str, str] = {
        "Content-Type": content_type,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Resource-Policy": "cross-origin",
        # Safe without Access-Control-Allow-Credentials; needed for opaque-origin sandboxed ES module/fetch loads.
        "Access-Control-Allow-Origin": "*",
    }
    lower_ct = content_type.lower()
    if lower_ct.startswith("text/html"):
        headers["Content-Security-Policy"] = build_portal_csp(origin)
        headers["X-Frame-Options"] = "DENY"
        headers["Cache-Control"] = "private, no-store"
        headers["Pragma"] = "no-cache"
    elif lower_ct.startswith("image/svg+xml"):
        headers["Content-Security-Policy"] = _SVG_PORTAL_CSP
        headers["X-Frame-Options"] = "DENY"
        headers["Cache-Control"] = (
            "private, max-age=31536000, immutable" if is_immutable_portal_asset(rel_path) else "private, no-store"
        )
    elif is_immutable_portal_asset(rel_path):
        headers["Cache-Control"] = "private, max-age=31536000, immutable"
    else:
        headers["Cache-Control"] = "private, no-store"
    if etag:
        headers["ETag"] = f'"{etag}"' if not etag.startswith('"') else etag
    if content_length is not None and content_length >= 0:
        headers["Content-Length"] = str(content_length)
    return headers


__all__ = [
    "PortalTicket",
    "PortalTicketConfigurationError",
    "PortalTicketError",
    "PortalTicketLogFilter",
    "PortalTicketSigner",
    "build_portal_csp",
    "build_portal_headers",
    "check_raw_portal_path",
    "effective_portal_enabled",
    "install_portal_access_log_filter",
    "redact_portal_ticket_in_text",
    "resolve_portal_asset",
    "resolve_portal_csp_origin",
    "resolve_safe_origin_from_url",
    "resolve_safe_request_origin",
]
