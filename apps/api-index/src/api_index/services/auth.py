"""DB-managed SHA-256 API token authentication, repo scoping, bootstrap ADMIN_API_TOKEN, and per-token rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from api_index.repositories.protocol import ApiIndexRepository
from factory_core.db.types import TokenRole, TokenScopeMode

READ_TOKEN_PREFIX = "eidos_rk_"
ADMIN_TOKEN_PREFIX = "eidos_ak_"
BOOTSTRAP_ADMIN_PRINCIPAL_ID = "bootstrap_admin"

_logger = logging.getLogger(__name__)


class AuthError(RuntimeError):
    """Authentication or authorization failure carrying an HTTP status code (401 or 403)."""

    def __init__(self, message: str, *, status_code: int = 401) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    """Verified API caller principal (DB-managed token or bootstrap ADMIN_API_TOKEN)."""

    token_id: int | None
    name: str
    role: TokenRole
    scope_mode: TokenScopeMode
    repo_ids: frozenset[int]
    rate_limit_rpm: int | None
    is_bootstrap: bool = False
    expires_at: datetime | None = None

    @property
    def rate_limit_key(self) -> str:
        """Stable rate-limit bucket key derived strictly from authenticated token identity."""
        return BOOTSTRAP_ADMIN_PRINCIPAL_ID if self.token_id is None else f"token:{self.token_id}"

    @property
    def actor_label(self) -> str:
        """Human-readable audit actor identifier (never contains raw secret material)."""
        if self.is_bootstrap:
            return "bootstrap-admin"
        return f"token:{self.token_id}:{self.name}"

    def can_access_repo(self, repo_id: int) -> bool:
        """Return True if this principal is authorized to read repo_id."""
        if self.role == "admin" or self.scope_mode == "all_repos":
            return True
        return repo_id in self.repo_ids

    def require_admin(self) -> None:
        """Raise AuthError(403) unless this principal holds the admin role."""
        if self.role != "admin":
            raise AuthError("Admin role is required for this endpoint.", status_code=403)

    def require_repo_access(self, repo_id: int) -> None:
        """Raise AuthError(403) unless this principal is authorized to access repo_id."""
        if not self.can_access_repo(repo_id):
            raise AuthError(f"Token is not authorized to access repository {repo_id}.", status_code=403)


def hash_api_token(plaintext_token: str) -> str:
    """Compute the lowercase 64-character SHA-256 hex digest stored in api_tokens.token_hash."""
    return hashlib.sha256(plaintext_token.encode("utf-8")).hexdigest()


def verify_api_token_hash(plaintext_token: str, expected_hash: str) -> bool:
    """Verify a plaintext API token against its stored SHA-256 digest in constant time."""
    actual = hash_api_token(plaintext_token).encode("ascii")
    expected = expected_hash.strip().lower().encode("ascii")
    return hmac.compare_digest(actual, expected)


def generate_api_token(role: TokenRole = "read") -> tuple[str, str, str]:
    """Generate a high-entropy API token returning ``(plaintext_token, token_prefix, token_hash)``."""
    if role == "read":
        prefix = READ_TOKEN_PREFIX
    elif role == "admin":
        prefix = ADMIN_TOKEN_PREFIX
    else:
        raise ValueError(f"Unsupported token role: {role!r}")
    plaintext = f"{prefix}{secrets.token_hex(24)}"
    token_prefix = plaintext[:16]
    token_hash = hash_api_token(plaintext)
    return plaintext, token_prefix, token_hash


def extract_bearer_token(authorization_header: str | None) -> str:
    """Extract and validate a Bearer token from an Authorization HTTP header, raising AuthError(401) on failure."""
    if not authorization_header:
        raise AuthError("Missing Authorization header.", status_code=401)
    parts = authorization_header.strip().split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AuthError("Authorization header must use 'Bearer <token>' format.", status_code=401)
    token = parts[1].strip()
    if not token or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in token):
        raise AuthError("Malformed Bearer token.", status_code=401)
    return token


class TokenAuthenticator:
    """Authenticates Bearer tokens against bootstrap ADMIN_API_TOKEN and PostgreSQL api_tokens."""

    def __init__(
        self,
        store: ApiIndexRepository,
        *,
        bootstrap_admin_token: str | None = None,
        bootstrap_admin_token_env: str = "ADMIN_API_TOKEN",
        host_env: Mapping[str, str] | None = None,
        touch_debounce_seconds: float = 60.0,
        max_debounce_entries: int = 10_000,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._bootstrap_admin_token = bootstrap_admin_token
        self._bootstrap_admin_token_env = bootstrap_admin_token_env
        self._host_env = host_env
        self._touch_debounce_seconds = max(0.0, touch_debounce_seconds)
        self._max_debounce_entries = max(1, max_debounce_entries)
        self._monotonic = monotonic_clock
        self._last_touch: OrderedDict[int, float] = OrderedDict()

    def _resolve_bootstrap_token(self) -> str:
        if self._bootstrap_admin_token is not None:
            return self._bootstrap_admin_token.strip()
        source = os.environ if self._host_env is None else self._host_env
        return source.get(self._bootstrap_admin_token_env, "").strip()

    async def _maybe_touch_last_used(self, token_id: int, used_at: datetime) -> None:
        now_mono = self._monotonic()
        last = self._last_touch.get(token_id)
        if last is not None and (now_mono - last) < self._touch_debounce_seconds:
            self._last_touch.move_to_end(token_id)
            return
        self._last_touch[token_id] = now_mono
        self._last_touch.move_to_end(token_id)
        while len(self._last_touch) > self._max_debounce_entries:
            self._last_touch.popitem(last=False)
        try:
            await self._store.touch_token_last_used(token_id, used_at=used_at)
        except Exception as exc:
            # Non-fatal on transient DB errors so valid authenticated requests are never rejected.
            _logger.warning("Failed to update api_tokens.last_used_at for token_id=%s: %s", token_id, exc)

    async def authenticate_bearer(
        self,
        authorization_header: str | None,
        *,
        now: datetime | None = None,
    ) -> AuthenticatedPrincipal:
        """Authenticate an HTTP Authorization header and return the verified principal."""
        token = extract_bearer_token(authorization_header)
        return await self.authenticate_token(token, now=now)

    async def authenticate_token(
        self,
        plaintext_token: str,
        *,
        now: datetime | None = None,
    ) -> AuthenticatedPrincipal:
        """Authenticate a raw API token against bootstrap ADMIN_API_TOKEN or DB api_tokens."""
        cleaned = plaintext_token.strip()
        if not cleaned or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
            raise AuthError("Invalid API token.", status_code=401)

        bootstrap = self._resolve_bootstrap_token()
        if bootstrap and hmac.compare_digest(cleaned.encode("utf-8"), bootstrap.encode("utf-8")):
            return AuthenticatedPrincipal(
                token_id=None,
                name="bootstrap-admin",
                role="admin",
                scope_mode="all_repos",
                repo_ids=frozenset(),
                rate_limit_rpm=None,
                is_bootstrap=True,
            )

        token_hash = hash_api_token(cleaned)
        record = await self._store.get_api_token_by_hash(token_hash)
        if record is None or not verify_api_token_hash(cleaned, record.token_hash):
            raise AuthError("Invalid API token.", status_code=401)
        if record.revoked_at is not None:
            raise AuthError("API token has been revoked.", status_code=401)
        current_time = (
            now.astimezone(UTC) if (now and now.tzinfo) else (now.replace(tzinfo=UTC) if now else datetime.now(UTC))
        )
        if record.expires_at is not None and record.expires_at <= current_time:
            raise AuthError("API token has expired.", status_code=401)

        await self._maybe_touch_last_used(record.id, current_time)
        return AuthenticatedPrincipal(
            token_id=record.id,
            name=record.name,
            role=record.role,
            scope_mode=record.scope_mode,
            repo_ids=frozenset(record.repo_ids),
            rate_limit_rpm=record.rate_limit_rpm,
            is_bootstrap=False,
            expires_at=record.expires_at,
        )


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Result of evaluating a single token rate-limit check."""

    allowed: bool
    limit_rpm: int
    remaining: int
    retry_after_seconds: float


@dataclass(slots=True)
class _Bucket:
    tokens: float
    last_refill: float
    last_seen: float


class TokenRateLimiter:
    """O(1)-memory token-bucket rate limiter keyed strictly on authenticated token_id or 'bootstrap_admin'."""

    def __init__(
        self,
        *,
        max_buckets: int = 10_000,
        stale_seconds: float = 300.0,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_buckets < 1:
            raise ValueError("max_buckets must be >= 1.")
        self._max_buckets = max_buckets
        self._stale_seconds = max(1.0, stale_seconds)
        self._clock = monotonic_clock
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._lock = threading.Lock()

    def _evict_if_needed(self, now: float) -> None:
        while self._buckets:
            oldest_key, oldest_bucket = next(iter(self._buckets.items()))
            if (now - oldest_bucket.last_seen) >= self._stale_seconds or len(self._buckets) > self._max_buckets:
                del self._buckets[oldest_key]
            else:
                break

    def check(
        self,
        principal_key: str,
        *,
        limit_rpm: int,
        cost: float = 1.0,
        now_monotonic: float | None = None,
    ) -> RateLimitDecision:
        """Consume ``cost`` tokens from ``principal_key``'s bucket at ``limit_rpm`` requests/minute."""
        if not principal_key.strip():
            raise ValueError("principal_key must not be empty.")
        if limit_rpm < 1:
            raise ValueError("limit_rpm must be >= 1.")
        if cost <= 0.0:
            raise ValueError("cost must be > 0.")

        now = self._clock() if now_monotonic is None else now_monotonic
        rate_per_sec = limit_rpm / 60.0
        capacity = float(limit_rpm)

        with self._lock:
            bucket = self._buckets.get(principal_key)
            if bucket is None:
                bucket = _Bucket(tokens=capacity, last_refill=now, last_seen=now)
                self._buckets[principal_key] = bucket
            else:
                elapsed = max(0.0, now - bucket.last_refill)
                bucket.tokens = min(capacity, bucket.tokens + elapsed * rate_per_sec)
                bucket.last_refill = now
                bucket.last_seen = now
                self._buckets.move_to_end(principal_key)

            self._evict_if_needed(now)

            if bucket.tokens >= cost:
                bucket.tokens -= cost
                return RateLimitDecision(
                    allowed=True,
                    limit_rpm=limit_rpm,
                    remaining=max(0, int(bucket.tokens)),
                    retry_after_seconds=0.0,
                )

            deficit = cost - bucket.tokens
            retry_after = max(0.001, deficit / rate_per_sec)
            return RateLimitDecision(
                allowed=False,
                limit_rpm=limit_rpm,
                remaining=0,
                retry_after_seconds=retry_after,
            )

    @property
    def bucket_count(self) -> int:
        with self._lock:
            return len(self._buckets)


__all__ = [
    "ADMIN_TOKEN_PREFIX",
    "BOOTSTRAP_ADMIN_PRINCIPAL_ID",
    "READ_TOKEN_PREFIX",
    "AuthError",
    "AuthenticatedPrincipal",
    "RateLimitDecision",
    "TokenAuthenticator",
    "TokenRateLimiter",
    "extract_bearer_token",
    "generate_api_token",
    "hash_api_token",
    "verify_api_token_hash",
]
