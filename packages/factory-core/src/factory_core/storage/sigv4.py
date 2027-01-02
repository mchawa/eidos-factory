"""Pure-stdlib AWS Signature Version 4 (SigV4) request signer and presigned GET URL generator for S3/RustFS."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import SplitResult, quote, unquote, urlsplit, urlunsplit

EMPTY_PAYLOAD_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"
_SERVICE = "s3"
_ALGORITHM = "AWS4-HMAC-SHA256"
_MAX_PRESIGN_SECONDS = 604_800  # 7 days per AWS SigV4 specification


@dataclass(frozen=True, slots=True)
class SigV4Credentials:
    """AWS SigV4 credentials for S3-compatible object storage (RustFS, AWS S3, GCS, R2)."""

    access_key_id: str
    secret_access_key: str = field(repr=False)
    region: str = "us-east-1"
    session_token: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.access_key_id.strip():
            raise ValueError("SigV4 access_key_id must not be empty.")
        if not self.secret_access_key.strip():
            raise ValueError("SigV4 secret_access_key must not be empty.")
        if not self.region.strip():
            raise ValueError("SigV4 region must not be empty.")


def _uri_encode(value: str, *, safe: str = "-_.~") -> str:
    return quote(value, safe=safe)


def _canonical_host(parsed: SplitResult) -> str:
    """Canonicalize Host header omitting default :80 (http) and :443 (https) ports."""
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("URL must include a hostname for SigV4 signing.")
    host = hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = parsed.port
    scheme = parsed.scheme.lower()
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return host
    return f"{host}:{port}"


def _canonical_uri(path: str) -> str:
    if not path:
        return "/"
    segments = path.split("/")
    encoded = "/".join(_uri_encode(unquote(seg)) for seg in segments)
    return encoded if encoded.startswith("/") else f"/{encoded}"


def _parse_query_params(query: str) -> list[tuple[str, str]]:
    """Parse a raw URL query string via RFC 3986 percent-decoding (preserving literal '+' instead of space)."""
    if not query:
        return []
    pairs: list[tuple[str, str]] = []
    for part in query.split("&"):
        if not part:
            continue
        if "=" in part:
            raw_k, raw_v = part.split("=", 1)
            pairs.append((unquote(raw_k), unquote(raw_v)))
        else:
            pairs.append((unquote(part), ""))
    return pairs


def _canonical_query_string(params: list[tuple[str, str]]) -> str:
    encoded_pairs = [(_uri_encode(k), _uri_encode(v)) for k, v in params]
    encoded_pairs.sort(key=lambda pair: (pair[0], pair[1]))
    return "&".join(f"{k}={v}" for k, v in encoded_pairs)


_MANAGED_SIGV4_HEADERS: frozenset[str] = frozenset(
    {
        "authorization",
        "host",
        "x-amz-date",
        "x-amz-content-sha256",
        "x-amz-security-token",
    }
)


def _normalize_header_value(value: str) -> str:
    return " ".join(value.strip().split())


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_access_key: str, date_stamp: str, region: str) -> bytes:
    k_date = _hmac_sha256(f"AWS4{secret_access_key}".encode(), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, _SERVICE)
    return _hmac_sha256(k_service, "aws4_request")


def _utc_timestamp(now: datetime | None) -> tuple[str, str]:
    dt = (now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)) if now else datetime.now(UTC)
    return dt.strftime("%Y%m%dT%H%M%SZ"), dt.strftime("%Y%m%d")


def sign_s3_request(
    method: str,
    url: str,
    *,
    credentials: SigV4Credentials,
    headers: Mapping[str, str] | None = None,
    payload_sha256: str = EMPTY_PAYLOAD_SHA256,
    now: datetime | None = None,
) -> dict[str, str]:
    """Sign an S3 HTTP request with AWS SigV4 and return the complete header dictionary.

    Supports explicit SHA-256 hex digests (for verified streaming PUT uploads), ``EMPTY_PAYLOAD_SHA256``,
    or ``UNSIGNED_PAYLOAD``.
    """
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme for SigV4 signing: {parsed.scheme!r}")
    amz_date, date_stamp = _utc_timestamp(now)
    host = _canonical_host(parsed)

    canonical_map: dict[str, str] = {}
    out_headers: dict[str, str] = {}
    grouped_values: dict[str, list[str]] = {}
    out_key_names: dict[str, str] = {}
    if headers:
        for k, v in headers.items():
            lower_k = k.lower().strip()
            if not lower_k or lower_k in _MANAGED_SIGV4_HEADERS:
                continue
            norm_v = _normalize_header_value(v)
            if lower_k not in grouped_values:
                grouped_values[lower_k] = [norm_v]
                out_key_names[lower_k] = k.strip()
            else:
                grouped_values[lower_k].append(norm_v)
    for lower_k, vals in grouped_values.items():
        merged = ",".join(sorted(vals)) if len(vals) > 1 else vals[0]
        canonical_map[lower_k] = merged
        out_headers[out_key_names[lower_k]] = merged

    canonical_map["host"] = host
    canonical_map["x-amz-date"] = amz_date
    canonical_map["x-amz-content-sha256"] = payload_sha256
    out_headers["Host"] = host
    out_headers["x-amz-date"] = amz_date
    out_headers["x-amz-content-sha256"] = payload_sha256
    if credentials.session_token:
        canonical_map["x-amz-security-token"] = _normalize_header_value(credentials.session_token)
        out_headers["x-amz-security-token"] = credentials.session_token

    sorted_keys = sorted(canonical_map.keys())
    canonical_headers = "".join(f"{k}:{canonical_map[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    query_params = _parse_query_params(parsed.query)
    canonical_request = "\n".join(
        [
            method.upper(),
            _canonical_uri(parsed.path),
            _canonical_query_string(query_params),
            canonical_headers,
            signed_headers,
            payload_sha256,
        ]
    )
    credential_scope = f"{date_stamp}/{credentials.region}/{_SERVICE}/aws4_request"
    string_to_sign = "\n".join(
        [
            _ALGORITHM,
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    sig_key = _signing_key(credentials.secret_access_key, date_stamp, credentials.region)
    signature = hmac.new(sig_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out_headers["Authorization"] = (
        f"{_ALGORITHM} Credential={credentials.access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out_headers


def presign_s3_get_url(
    url: str,
    *,
    credentials: SigV4Credentials,
    expires_seconds: int = 300,
    extra_query_params: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> str:
    """Generate an AWS SigV4 query-authenticated presigned GET URL with canonicalized Host header."""
    if not (1 <= expires_seconds <= _MAX_PRESIGN_SECONDS):
        raise ValueError(f"expires_seconds must be between 1 and {_MAX_PRESIGN_SECONDS}.")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme for SigV4 presigning: {parsed.scheme!r}")
    amz_date, date_stamp = _utc_timestamp(now)
    host = _canonical_host(parsed)
    credential_scope = f"{date_stamp}/{credentials.region}/{_SERVICE}/aws4_request"

    params: list[tuple[str, str]] = _parse_query_params(parsed.query)
    if extra_query_params:
        for k, v in extra_query_params.items():
            params.append((k, v))
    params.extend(
        [
            ("X-Amz-Algorithm", _ALGORITHM),
            ("X-Amz-Credential", f"{credentials.access_key_id}/{credential_scope}"),
            ("X-Amz-Date", amz_date),
            ("X-Amz-Expires", str(expires_seconds)),
            ("X-Amz-SignedHeaders", "host"),
        ]
    )
    if credentials.session_token:
        params.append(("X-Amz-Security-Token", credentials.session_token))

    canonical_qs = _canonical_query_string(params)
    canonical_request = "\n".join(
        [
            "GET",
            _canonical_uri(parsed.path),
            canonical_qs,
            f"host:{host}\n",
            "host",
            UNSIGNED_PAYLOAD,
        ]
    )
    string_to_sign = "\n".join(
        [
            _ALGORITHM,
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    sig_key = _signing_key(credentials.secret_access_key, date_stamp, credentials.region)
    signature = hmac.new(sig_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    final_query = f"{canonical_qs}&X-Amz-Signature={signature}"
    return urlunsplit((parsed.scheme, host, _canonical_uri(parsed.path), final_query, ""))


__all__ = [
    "EMPTY_PAYLOAD_SHA256",
    "UNSIGNED_PAYLOAD",
    "SigV4Credentials",
    "presign_s3_get_url",
    "sign_s3_request",
]
