"""Pure-stdlib RS256 GitHub App JWT signer and thread-safe installation token cache."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import logging
import math
import secrets
import socket
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

import httpx
import orjson

from factory_core.security import (
    INT64_MAX,
    MAX_PRIVATE_KEY_BYTES,
    MIN_RSA_KEY_BITS,
    GitHubAppAuthConfig,
    contains_pem_material,
    redact_secrets,
    resolve_pem_secret_env,
    resolve_secret_file,
    validate_clone_url,
)

_logger = logging.getLogger(__name__)

DEFAULT_GITHUB_API_BASE_URL = "https://api.github.com"
DEFAULT_GITHUB_API_VERSION = "2022-11-28"
DEFAULT_GITHUB_API_TIMEOUT_SECONDS = 15.0
DEFAULT_REFRESH_SKEW_SECONDS = 300
DEFAULT_JWT_IAT_SKEW_SECONDS = 60
DEFAULT_JWT_TTL_SECONDS = 480
MAX_JWT_LIFETIME_SECONDS = 600
MAX_RSA_KEY_BITS = 16384
MAX_GITHUB_API_RESPONSE_BYTES = 64 * 1024

# RFC 8017 §9.2 Note 1 DigestInfo DER prefix for SHA-256 (19 bytes).
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
# OID 1.2.840.113549.1.1.1 (rsaEncryption).
_RSA_ENCRYPTION_OID_BYTES = bytes.fromhex("2a864886f70d010101")

_PKCS1_HEADER = "-----BEGIN RSA PRIVATE KEY-----"
_PKCS1_FOOTER = "-----END RSA PRIVATE KEY-----"
_PKCS8_HEADER = "-----BEGIN PRIVATE KEY-----"
_PKCS8_FOOTER = "-----END PRIVATE KEY-----"
_ENCRYPTED_MARKERS = ("ENCRYPTED PRIVATE KEY", "PROC-TYPE: 4,ENCRYPTED", "DEK-INFO:")

GITHUB_APP_PERMISSIONS_READ: Mapping[str, str] = MappingProxyType({"contents": "read"})
GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN: Mapping[str, str] = MappingProxyType(
    {"contents": "read", "administration": "write"}
)

DnsResolver = Callable[..., list[Any]]
_CacheKey = tuple[str, int, int, str, str, tuple[tuple[str, str], ...]]


def _normalize_permissions(permissions: Mapping[str, str] | None) -> tuple[tuple[str, str], ...]:
    """Validate and canonicalize GitHub App installation token permissions for minting & cache keys."""
    source = GITHUB_APP_PERMISSIONS_READ if permissions is None else permissions
    if not isinstance(source, Mapping) or not source:
        raise GitHubAppAuthError("GitHub App token permissions must be a non-empty mapping.")
    normalized: list[tuple[str, str]] = []
    for raw_key, raw_val in source.items():
        if not isinstance(raw_key, str) or not isinstance(raw_val, str):
            raise GitHubAppAuthError("GitHub App token permission keys and values must be strings.")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_key + raw_val):
            raise GitHubAppAuthError("GitHub App token permissions contain invalid entries.")
        key = raw_key.strip().lower()
        val = raw_val.strip().lower()
        if not key or not val:
            raise GitHubAppAuthError("GitHub App token permissions contain invalid entries.")
        normalized.append((key, val))
    normalized.sort()
    return tuple(normalized)


def validate_resolved_url_ips(
    url: str,
    *,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
    resolver: DnsResolver | None = None,
) -> None:
    """Resolve URL hostname via DNS and enforce SSRF IP policy across every returned A/AAAA record."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid URL '{url}': {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid HTTP(S) URL for DNS SSRF validation: {url!r}")

    origin_url = f"{scheme}://{parsed.netloc}"
    validate_clone_url(
        origin_url,
        allow_local_paths=False,
        allow_private_host=allow_private_host,
        allow_loopback=allow_loopback,
    )

    hostname = parsed.hostname.lower().rstrip(".")
    # Literal IP addresses were already validated by validate_clone_url above.
    try:
        ipaddress.ip_address(hostname)
        return
    except ValueError:
        pass

    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    resolve_fn = socket.getaddrinfo if resolver is None else resolver
    try:
        addr_infos = resolve_fn(hostname, effective_port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"DNS resolution failed for host '{hostname}': {exc}") from exc

    resolved_ips: list[str] = []
    seen_ips: set[str] = set()
    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%", 1)[0].strip()
        if ip_str and ip_str not in seen_ips:
            seen_ips.add(ip_str)
            resolved_ips.append(ip_str)

    if not resolved_ips:
        raise ValueError(f"DNS resolution returned no IP addresses for host '{hostname}'.")

    for ip_str in resolved_ips:
        ip_host = f"[{ip_str}]" if ":" in ip_str else ip_str
        ip_url = f"{scheme}://{ip_host}"
        validate_clone_url(
            ip_url,
            allow_local_paths=False,
            allow_private_host=allow_private_host,
            allow_loopback=allow_loopback,
        )


class _SSRFValidatingSyncTransport(httpx.HTTPTransport):
    """Synchronous HTTPTransport enforcing DNS-resolved IP SSRF validation before connecting."""

    def __init__(
        self,
        *,
        allow_private_host: bool = False,
        allow_loopback: bool = False,
        resolver: DnsResolver | None = None,
    ) -> None:
        super().__init__()
        self._allow_private_host = allow_private_host
        self._allow_loopback = allow_loopback
        self._resolver = resolver

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            validate_resolved_url_ips(
                str(request.url),
                allow_private_host=self._allow_private_host,
                allow_loopback=self._allow_loopback,
                resolver=self._resolver,
            )
        except ValueError as exc:
            raise httpx.ConnectError(f"Blocked by SSRF DNS validation: {exc}") from exc
        return super().handle_request(request)


class _SSRFValidatingAsyncTransport(httpx.AsyncHTTPTransport):
    """Async HTTPTransport enforcing non-blocking DNS-resolved IP SSRF validation before connecting."""

    def __init__(
        self,
        *,
        allow_private_host: bool = False,
        allow_loopback: bool = False,
        resolver: DnsResolver | None = None,
    ) -> None:
        super().__init__()
        self._allow_private_host = allow_private_host
        self._allow_loopback = allow_loopback
        self._resolver = resolver

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            await asyncio.to_thread(
                validate_resolved_url_ips,
                str(request.url),
                allow_private_host=self._allow_private_host,
                allow_loopback=self._allow_loopback,
                resolver=self._resolver,
            )
        except ValueError as exc:
            raise httpx.ConnectError(f"Blocked by SSRF DNS validation: {exc}") from exc
        return await super().handle_async_request(request)


class GitHubAppAuthError(RuntimeError):
    """Raised when GitHub App PEM parsing, JWT signing, or installation token exchange fails."""


@dataclass(frozen=True, slots=True)
class RSAPrivateKey:
    """Validated RSA private key parameters parsed strictly from PKCS#1 or PKCS#8 DER."""

    n: int
    e: int
    d: int

    def __repr__(self) -> str:
        return f"RSAPrivateKey(bits={self.n.bit_length()})"


@dataclass(frozen=True, slots=True)
class CachedInstallationToken:
    """In-memory cached GitHub App installation access token with UTC and monotonic expiry."""

    token: str
    expires_at: datetime
    expires_monotonic: float = 0.0

    def __repr__(self) -> str:
        return f"CachedInstallationToken(expires_at={self.expires_at.isoformat()!r})"


def _read_der_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    """Read one strict canonical ASN.1 DER tag-length-value element."""
    if offset >= len(data):
        raise GitHubAppAuthError("Malformed RSA private key DER: unexpected end of input.")
    tag = data[offset]
    offset += 1
    if offset >= len(data):
        raise GitHubAppAuthError("Malformed RSA private key DER: truncated length.")
    first_len = data[offset]
    offset += 1
    if first_len < 0x80:
        length = first_len
    elif first_len == 0x80:
        raise GitHubAppAuthError("Malformed RSA private key DER: indefinite length is forbidden.")
    else:
        num_len_bytes = first_len & 0x7F
        if num_len_bytes > 4 or offset + num_len_bytes > len(data):
            raise GitHubAppAuthError("Malformed RSA private key DER: invalid length field.")
        len_bytes = data[offset : offset + num_len_bytes]
        if len_bytes[0] == 0:
            raise GitHubAppAuthError("Malformed RSA private key DER: non-canonical length encoding.")
        length = int.from_bytes(len_bytes, "big")
        if length < 0x80:
            raise GitHubAppAuthError("Malformed RSA private key DER: non-minimal long length.")
        offset += num_len_bytes
    end = offset + length
    if end > len(data):
        raise GitHubAppAuthError("Malformed RSA private key DER: element exceeds buffer bounds.")
    return tag, data[offset:end], end


def _parse_der_integer(value: bytes) -> int:
    """Parse a strict canonical non-negative ASN.1 DER INTEGER."""
    if not value:
        raise GitHubAppAuthError("Malformed RSA private key DER: empty integer.")
    if value[0] & 0x80:
        raise GitHubAppAuthError("Malformed RSA private key DER: negative integer is forbidden.")
    if len(value) > 1 and value[0] == 0x00 and (value[1] & 0x80) == 0:
        raise GitHubAppAuthError("Malformed RSA private key DER: non-canonical integer padding.")
    return int.from_bytes(value, "big")


def _parse_pkcs1_rsa_private_key(der: bytes) -> RSAPrivateKey:
    """Parse and mathematically validate an unencrypted PKCS#1 RSAPrivateKey DER structure."""
    tag, seq_body, end = _read_der_tlv(der, 0)
    if tag != 0x30 or end != len(der):
        raise GitHubAppAuthError("Malformed PKCS#1 RSA private key: expected single SEQUENCE with no trailing data.")

    pos = 0
    ints: list[int] = []
    for _ in range(9):
        item_tag, item_val, pos = _read_der_tlv(seq_body, pos)
        if item_tag != 0x02:
            raise GitHubAppAuthError("Malformed PKCS#1 RSA private key: expected INTEGER fields.")
        ints.append(_parse_der_integer(item_val))
    if pos != len(seq_body):
        raise GitHubAppAuthError("Malformed PKCS#1 RSA private key: unexpected trailing fields.")

    version, n, e, d, p, q, dp, dq, qinv = ints
    if version != 0:
        raise GitHubAppAuthError("Unsupported PKCS#1 RSA private key version; only two-prime RSA keys are supported.")
    bits = n.bit_length()
    if bits < MIN_RSA_KEY_BITS:
        raise GitHubAppAuthError(f"RSA private key must be at least {MIN_RSA_KEY_BITS} bits.")
    if bits > MAX_RSA_KEY_BITS:
        raise GitHubAppAuthError(f"RSA private key must not exceed {MAX_RSA_KEY_BITS} bits.")
    if e < 3 or (e & 1) == 0 or e >= n:
        raise GitHubAppAuthError("Invalid RSA public exponent in private key.")
    if d <= 1 or d >= n:
        raise GitHubAppAuthError("Invalid RSA private exponent in private key.")
    if p <= 2 or q <= 2 or (p & 1) == 0 or (q & 1) == 0 or p == q or p * q != n:
        raise GitHubAppAuthError("RSA private key primes are invalid or do not match modulus.")
    # OpenSSL 3 / FIPS 186-4 compute d modulo Carmichael's lambda(n) = lcm(p - 1, q - 1), not always Euler's (p-1)(q-1).
    carmichael = math.lcm(p - 1, q - 1)
    if (e * d) % carmichael != 1:
        raise GitHubAppAuthError("RSA private key exponents fail consistency verification.")
    if dp != d % (p - 1) or dq != d % (q - 1) or qinv <= 0 or qinv >= p or (qinv * q) % p != 1:
        raise GitHubAppAuthError("RSA private key CRT parameters fail consistency verification.")
    return RSAPrivateKey(n=n, e=e, d=d)


def _parse_pkcs8_rsa_private_key(der: bytes) -> RSAPrivateKey:
    """Parse an unencrypted PKCS#8 PrivateKeyInfo DER structure containing an RSA key."""
    tag, seq_body, end = _read_der_tlv(der, 0)
    if tag != 0x30 or end != len(der):
        raise GitHubAppAuthError("Malformed PKCS#8 private key: expected single SEQUENCE with no trailing data.")

    pos = 0
    ver_tag, ver_val, pos = _read_der_tlv(seq_body, pos)
    if ver_tag != 0x02 or _parse_der_integer(ver_val) != 0:
        raise GitHubAppAuthError("Unsupported PKCS#8 private key version.")

    alg_tag, alg_body, pos = _read_der_tlv(seq_body, pos)
    if alg_tag != 0x30:
        raise GitHubAppAuthError("Malformed PKCS#8 private key: expected AlgorithmIdentifier SEQUENCE.")
    alg_pos = 0
    oid_tag, oid_val, alg_pos = _read_der_tlv(alg_body, alg_pos)
    if oid_tag != 0x06 or oid_val != _RSA_ENCRYPTION_OID_BYTES:
        raise GitHubAppAuthError("Unsupported PKCS#8 private key algorithm; only RSA keys are supported.")
    if alg_pos < len(alg_body):
        param_tag, param_val, alg_pos = _read_der_tlv(alg_body, alg_pos)
        if param_tag != 0x05 or param_val != b"" or alg_pos != len(alg_body):
            raise GitHubAppAuthError("Malformed PKCS#8 RSA AlgorithmIdentifier parameters.")

    key_tag, key_val, pos = _read_der_tlv(seq_body, pos)
    if key_tag != 0x04 or pos != len(seq_body):
        raise GitHubAppAuthError("Malformed PKCS#8 private key: expected single privateKey OCTET STRING.")
    return _parse_pkcs1_rsa_private_key(key_val)


def parse_rsa_private_key_pem(pem_text: str) -> RSAPrivateKey:
    """Decode and validate an unencrypted PKCS#1 or PKCS#8 RSA private key from PEM text."""
    if not isinstance(pem_text, str) or not pem_text.strip():
        raise GitHubAppAuthError("GitHub App private key PEM is empty.")
    if "\x00" in pem_text:
        raise GitHubAppAuthError("GitHub App private key PEM contains forbidden null bytes.")
    if len(pem_text.encode("utf-8")) > MAX_PRIVATE_KEY_BYTES:
        raise GitHubAppAuthError(
            f"GitHub App private key PEM exceeds maximum allowed size ({MAX_PRIVATE_KEY_BYTES} bytes)."
        )

    normalized = pem_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        raise GitHubAppAuthError("GitHub App private key PEM is empty.")
    upper = normalized.upper()
    if any(marker in upper for marker in _ENCRYPTED_MARKERS):
        raise GitHubAppAuthError("Encrypted GitHub App private keys are not supported; provide an unencrypted PEM.")

    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    if len(lines) < 3:
        raise GitHubAppAuthError("Malformed GitHub App private key PEM.")

    if lines[0] == _PKCS1_HEADER and lines[-1] == _PKCS1_FOOTER:
        kind = "pkcs1"
    elif lines[0] == _PKCS8_HEADER and lines[-1] == _PKCS8_FOOTER:
        kind = "pkcs8"
    else:
        raise GitHubAppAuthError("Unsupported PEM format; expected PKCS#1 RSA or PKCS#8 PRIVATE KEY.")

    b64_payload = "".join(lines[1:-1])
    if "-----" in b64_payload or not b64_payload:
        raise GitHubAppAuthError("Malformed GitHub App private key PEM body.")
    try:
        der = base64.b64decode(b64_payload, validate=True)
    except (ValueError, TypeError):
        raise GitHubAppAuthError("Malformed base64 encoding in GitHub App private key PEM.") from None

    return _parse_pkcs1_rsa_private_key(der) if kind == "pkcs1" else _parse_pkcs8_rsa_private_key(der)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _rsa_pkcs1_v15_sha256_sign(key: RSAPrivateKey, message: bytes) -> bytes:
    """Sign message using RSASSA-PKCS1-v1_5 with SHA-256, Chaum blinding, and fault self-check."""
    digest = hashlib.sha256(message).digest()
    digest_info = _SHA256_DIGEST_INFO_PREFIX + digest
    modulus_bytes = (key.n.bit_length() + 7) // 8
    ps_len = modulus_bytes - len(digest_info) - 3
    if ps_len < 8:
        raise GitHubAppAuthError("RSA modulus is too small for SHA-256 PKCS#1 v1.5 padding.")
    em = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + digest_info
    m = int.from_bytes(em, "big")

    while True:
        r = secrets.randbelow(key.n - 2) + 2
        if math.gcd(r, key.n) == 1:
            break
    blinded = (m * pow(r, key.e, key.n)) % key.n
    sig_blinded = pow(blinded, key.d, key.n)
    sig_int = (sig_blinded * pow(r, -1, key.n)) % key.n
    if pow(sig_int, key.e, key.n) != m:
        raise GitHubAppAuthError("Generated RS256 signature failed public-exponent verification.")
    return sig_int.to_bytes(modulus_bytes, "big")


def sign_rs256_jwt(
    app_id: int,
    private_key_pem: str,
    *,
    now: datetime | None = None,
    iat_skew_seconds: int = DEFAULT_JWT_IAT_SKEW_SECONDS,
    ttl_seconds: int = DEFAULT_JWT_TTL_SECONDS,
) -> str:
    """Mint a short-lived RS256 GitHub App JWT with strict iat/exp bounds (<= 600s total lifetime)."""
    if isinstance(app_id, bool) or not isinstance(app_id, int) or app_id < 1 or app_id > INT64_MAX:
        raise GitHubAppAuthError("'app_id' must be a positive 64-bit integer.")
    if isinstance(iat_skew_seconds, bool) or not isinstance(iat_skew_seconds, int) or iat_skew_seconds < 0:
        raise GitHubAppAuthError("'iat_skew_seconds' must be a non-negative integer.")
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds < 1:
        raise GitHubAppAuthError("'ttl_seconds' must be a positive integer.")
    if iat_skew_seconds + ttl_seconds > MAX_JWT_LIFETIME_SECONDS:
        raise GitHubAppAuthError(
            f"GitHub App JWT lifetime (iat_skew + ttl) must not exceed {MAX_JWT_LIFETIME_SECONDS} seconds."
        )

    key = parse_rsa_private_key_pem(private_key_pem)
    current = (
        (now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC))
        if now is not None
        else datetime.now(UTC)
    )
    now_ts = int(current.timestamp())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {
        "iat": now_ts - iat_skew_seconds,
        "exp": now_ts + ttl_seconds,
        "iss": str(app_id),
    }
    encoded_header = _b64url_encode(orjson.dumps(header, option=orjson.OPT_SORT_KEYS))
    encoded_payload = _b64url_encode(orjson.dumps(payload, option=orjson.OPT_SORT_KEYS))
    signing_input = f"{encoded_header}.{encoded_payload}".encode("ascii")
    signature = _rsa_pkcs1_v15_sha256_sign(key, signing_input)
    return f"{encoded_header}.{encoded_payload}.{_b64url_encode(signature)}"


def _normalize_api_base_url(
    api_base_url: str,
    *,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
) -> str:
    if not isinstance(api_base_url, str) or not api_base_url:
        raise GitHubAppAuthError("GitHub API base URL must be a non-empty string.")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\\" for ch in api_base_url):
        raise GitHubAppAuthError("GitHub API base URL must not contain whitespace, control characters, or backslashes.")
    candidate = api_base_url.rstrip("/")
    try:
        validated = validate_clone_url(
            candidate,
            forge="github",
            allow_local_paths=False,
            allow_private_host=allow_private_host,
            allow_loopback=allow_loopback,
        )
    except ValueError as exc:
        raise GitHubAppAuthError(f"Blocked GitHub API base URL: {exc}") from None

    parsed = urlsplit(validated)
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower().rstrip(".")
    host_part = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
    port = parsed.port
    if port is not None and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
        host_part = f"{host_part}:{port}"
    path = parsed.path.rstrip("/")
    return f"{scheme}://{host_part}{path}"


def _parse_github_expiry(raw: object) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise GitHubAppAuthError("GitHub installation token response is missing 'expires_at'.")
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        raise GitHubAppAuthError("GitHub installation token response contains invalid 'expires_at'.") from None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


class GitHubAppTokenManager:
    """Thread-safe per-installation in-memory cache and auto-rotator for GitHub App access tokens."""

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = DEFAULT_GITHUB_API_TIMEOUT_SECONDS,
        refresh_skew_seconds: int = DEFAULT_REFRESH_SKEW_SECONDS,
        allowed_secret_envs: Collection[str] | None = None,
        allowed_secret_file_dirs: Sequence[str | Path] | None = None,
        host_env: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic_clock: Callable[[], float] | None = None,
        allow_private_host: bool = False,
        allow_loopback: bool = False,
        dns_resolver: DnsResolver | None = None,
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be a finite number > 0.")
        if (
            isinstance(refresh_skew_seconds, bool)
            or not isinstance(refresh_skew_seconds, int)
            or refresh_skew_seconds < 0
        ):
            raise ValueError("refresh_skew_seconds must be a non-negative integer.")

        self.allow_private_host = bool(allow_private_host)
        self.allow_loopback = bool(allow_loopback)
        self._dns_resolver = dns_resolver
        self._owns_client = http_client is None
        self._client = (
            http_client
            if http_client is not None
            else httpx.Client(
                timeout=timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=_SSRFValidatingSyncTransport(
                    allow_private_host=self.allow_private_host,
                    allow_loopback=self.allow_loopback,
                    resolver=dns_resolver,
                ),
            )
        )
        self.timeout_seconds = float(timeout_seconds)
        self.refresh_skew_seconds = refresh_skew_seconds
        self.allowed_secret_envs = (
            frozenset(name.strip().upper() for name in allowed_secret_envs if name.strip())
            if allowed_secret_envs is not None
            else None
        )
        self.allowed_secret_file_dirs = (
            tuple(str(d) for d in allowed_secret_file_dirs) if allowed_secret_file_dirs is not None else None
        )
        self._host_env = host_env
        self._clock = clock or (lambda: datetime.now(UTC))
        self._monotonic_clock = monotonic_clock or time.monotonic

        self._map_lock = threading.Lock()
        self._key_locks: dict[_CacheKey, threading.Lock] = {}
        self._cache: dict[_CacheKey, CachedInstallationToken] = {}

    def close(self) -> None:
        """Close the owned synchronous httpx.Client."""
        if self._owns_client:
            self._client.close()

    def _now(self) -> datetime:
        now = self._clock()
        return now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)

    def _monotonic_now(self) -> float:
        return float(self._monotonic_clock())

    def _cache_key(
        self,
        config: GitHubAppAuthConfig,
        api_base_url: str,
        *,
        permissions: Mapping[str, str] | None = None,
    ) -> _CacheKey:
        return (
            _normalize_api_base_url(
                api_base_url,
                allow_private_host=self.allow_private_host,
                allow_loopback=self.allow_loopback,
            ),
            config.app_id,
            config.installation_id,
            config.key_source_kind,
            config.key_ref,
            _normalize_permissions(permissions),
        )

    def _lock_for(self, key: _CacheKey) -> threading.Lock:
        with self._map_lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def _is_fresh(self, entry: CachedInstallationToken, now: datetime, mono_now: float) -> bool:
        wall_fresh = now + timedelta(seconds=self.refresh_skew_seconds) < entry.expires_at
        mono_fresh = mono_now + float(self.refresh_skew_seconds) < entry.expires_monotonic
        return wall_fresh and mono_fresh

    def _load_pem(self, config: GitHubAppAuthConfig) -> str:
        try:
            if config.private_key_env is not None:
                return resolve_pem_secret_env(
                    config.private_key_env,
                    host_env=self._host_env,
                    allowed_envs=self.allowed_secret_envs,
                )
            assert config.private_key_file is not None
            return resolve_secret_file(
                config.private_key_file,
                allowed_dirs=self.allowed_secret_file_dirs,
            )
        except (ValueError, KeyError, OSError) as exc:
            raise GitHubAppAuthError(
                f"Failed to load GitHub App private key for app_id={config.app_id} "
                f"installation_id={config.installation_id}: {exc}"
            ) from None

    def _exchange_installation_token(
        self,
        config: GitHubAppAuthConfig,
        *,
        api_base_url: str,
        permissions: tuple[tuple[str, str], ...],
        now: datetime,
        mono_now: float,
    ) -> CachedInstallationToken:
        pem_text = self._load_pem(config)
        secrets_to_scrub: list[str] = [pem_text]
        app_jwt = ""
        minted_token = ""
        try:
            app_jwt = sign_rs256_jwt(config.app_id, pem_text, now=now)
            secrets_to_scrub.append(app_jwt)

            url = f"{api_base_url}/app/installations/{config.installation_id}/access_tokens"
            if self._dns_resolver is not None or (
                not self._owns_client and not isinstance(getattr(self._client, "_transport", None), httpx.MockTransport)
            ):
                try:
                    validate_resolved_url_ips(
                        url,
                        allow_private_host=self.allow_private_host,
                        allow_loopback=self.allow_loopback,
                        resolver=self._dns_resolver,
                    )
                except ValueError as exc:
                    raise GitHubAppAuthError(f"Blocked GitHub API host via DNS SSRF validation: {exc}") from None
            headers = {
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {app_jwt}",
                "X-GitHub-Api-Version": DEFAULT_GITHUB_API_VERSION,
                "User-Agent": "eidos-factory-worker-indexer",
            }
            with self._client.stream(
                "POST",
                url,
                headers=headers,
                json={"permissions": dict(permissions)},
                timeout=self.timeout_seconds,
                follow_redirects=False,
            ) as resp:
                status_code = resp.status_code
                if 300 <= status_code < 400:
                    raise GitHubAppAuthError(
                        f"GitHub App token exchange refused redirect (HTTP {status_code}) "
                        f"for app_id={config.app_id} installation_id={config.installation_id}."
                    )
                raw_cl = resp.headers.get("content-length")
                if raw_cl is not None:
                    try:
                        if int(raw_cl.strip()) > MAX_GITHUB_API_RESPONSE_BYTES:
                            raise GitHubAppAuthError(
                                f"GitHub App token exchange response exceeds maximum allowed size "
                                f"({MAX_GITHUB_API_RESPONSE_BYTES} bytes) for app_id={config.app_id} "
                                f"installation_id={config.installation_id}."
                            )
                    except ValueError:
                        pass
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes(chunk_size=8192):
                    total += len(chunk)
                    if total > MAX_GITHUB_API_RESPONSE_BYTES:
                        raise GitHubAppAuthError(
                            f"GitHub App token exchange response exceeds maximum allowed size "
                            f"({MAX_GITHUB_API_RESPONSE_BYTES} bytes) for app_id={config.app_id} "
                            f"installation_id={config.installation_id}."
                        )
                    chunks.append(chunk)
                content = b"".join(chunks)

            if status_code not in (200, 201):
                detail = ""
                try:
                    err_body = orjson.loads(content)
                    if isinstance(err_body, Mapping) and isinstance(err_body.get("message"), str):
                        detail = err_body["message"].strip()
                except (orjson.JSONDecodeError, ValueError):
                    detail = content.decode("utf-8", errors="replace").strip()
                safe_detail = redact_secrets(detail, secrets_to_scrub)[:200]
                if contains_pem_material(safe_detail):
                    safe_detail = "[REDACTED]"
                suffix = f": {safe_detail}" if safe_detail else ""
                raise GitHubAppAuthError(
                    f"GitHub App token exchange failed (HTTP {status_code}) "
                    f"for app_id={config.app_id} installation_id={config.installation_id}{suffix}"
                )

            try:
                body = orjson.loads(content)
            except (orjson.JSONDecodeError, ValueError):
                raise GitHubAppAuthError(
                    f"GitHub App token exchange returned invalid JSON "
                    f"for app_id={config.app_id} installation_id={config.installation_id}."
                ) from None
            if not isinstance(body, Mapping):
                raise GitHubAppAuthError(
                    f"GitHub App token exchange returned non-object payload "
                    f"for app_id={config.app_id} installation_id={config.installation_id}."
                )

            raw_token = body.get("token")
            if not isinstance(raw_token, str) or not raw_token.strip():
                raise GitHubAppAuthError(
                    f"GitHub App token exchange returned empty token "
                    f"for app_id={config.app_id} installation_id={config.installation_id}."
                )
            minted_token = raw_token.strip()
            secrets_to_scrub.append(minted_token)
            if any(ch in minted_token for ch in ("\r", "\n", "\x00")):
                raise GitHubAppAuthError(
                    f"GitHub App token exchange returned token with forbidden control characters "
                    f"for app_id={config.app_id} installation_id={config.installation_id}."
                )

            expires_at = _parse_github_expiry(body.get("expires_at"))
            if expires_at <= now:
                raise GitHubAppAuthError(
                    f"GitHub App installation token is already expired "
                    f"for app_id={config.app_id} installation_id={config.installation_id}."
                )

            ttl_seconds = (expires_at - now).total_seconds()
            expires_monotonic = mono_now + ttl_seconds
            _logger.debug(
                "Minted GitHub App installation token app_id=%d installation_id=%d key_source=%s expires_at=%s",
                config.app_id,
                config.installation_id,
                config.key_source_kind,
                expires_at.isoformat(),
            )
            return CachedInstallationToken(
                token=minted_token,
                expires_at=expires_at,
                expires_monotonic=expires_monotonic,
            )
        except GitHubAppAuthError as exc:
            raise GitHubAppAuthError(redact_secrets(str(exc), secrets_to_scrub)) from None
        except httpx.HTTPError as exc:
            safe_msg = redact_secrets(str(exc), secrets_to_scrub)[:200]
            if contains_pem_material(safe_msg):
                safe_msg = "[REDACTED]"
            raise GitHubAppAuthError(
                f"GitHub App token exchange HTTP error for app_id={config.app_id} "
                f"installation_id={config.installation_id}: {safe_msg}"
            ) from None

    def get_installation_token(
        self,
        config: GitHubAppAuthConfig,
        *,
        api_base_url: str = DEFAULT_GITHUB_API_BASE_URL,
        permissions: Mapping[str, str] | None = None,
    ) -> tuple[str, bool]:
        """Return ``(installation_token, from_cache)``, proactively refreshing before expiry."""
        key = self._cache_key(config, api_base_url, permissions=permissions)
        norm_base = key[0]
        canonical_perms = key[5]
        now = self._now()
        mono_now = self._monotonic_now()

        with self._map_lock:
            cached = self._cache.get(key)
        if cached is not None and self._is_fresh(cached, now, mono_now):
            return cached.token, True

        key_lock = self._lock_for(key)
        with key_lock:
            now = self._now()
            mono_now = self._monotonic_now()
            with self._map_lock:
                cached = self._cache.get(key)
            if cached is not None and self._is_fresh(cached, now, mono_now):
                return cached.token, True

            fresh = self._exchange_installation_token(
                config,
                api_base_url=norm_base,
                permissions=canonical_perms,
                now=now,
                mono_now=mono_now,
            )
            with self._map_lock:
                self._cache[key] = fresh
            return fresh.token, False

    def invalidate(
        self,
        config: GitHubAppAuthConfig,
        *,
        api_base_url: str = DEFAULT_GITHUB_API_BASE_URL,
        expected_token: str | None = None,
        permissions: Mapping[str, str] | None = None,
    ) -> None:
        """Evict a cached installation token (race-safe when expected_token is provided)."""
        key = self._cache_key(config, api_base_url, permissions=permissions)
        with self._map_lock:
            current = self._cache.get(key)
            if current is None:
                return
            if expected_token is None or current.token == expected_token:
                self._cache.pop(key, None)


__all__ = [
    "DEFAULT_GITHUB_API_BASE_URL",
    "DEFAULT_GITHUB_API_TIMEOUT_SECONDS",
    "DEFAULT_GITHUB_API_VERSION",
    "DEFAULT_JWT_IAT_SKEW_SECONDS",
    "DEFAULT_JWT_TTL_SECONDS",
    "DEFAULT_REFRESH_SKEW_SECONDS",
    "GITHUB_APP_PERMISSIONS_READ",
    "GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN",
    "MAX_GITHUB_API_RESPONSE_BYTES",
    "MAX_JWT_LIFETIME_SECONDS",
    "MAX_RSA_KEY_BITS",
    "CachedInstallationToken",
    "DnsResolver",
    "GitHubAppAuthError",
    "GitHubAppTokenManager",
    "RSAPrivateKey",
    "parse_rsa_private_key_pem",
    "sign_rs256_jwt",
    "validate_resolved_url_ips",
]
