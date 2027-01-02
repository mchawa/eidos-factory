"""Leader-elected GitHub Organization and GitLab Group auto-discovery with backoff and webhook provisioning."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import math
import random
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import httpx
from sqlalchemy.exc import IntegrityError, NoResultFound, SQLAlchemyError

from factory_core.db.types import (
    DISCOVERY_LEADER_LOCK_KEY,
    MAX_DISCOVERY_REGEX_TARGET_LEN,
    DiscoveryForgeKind,
    DiscoverySourceRecord,
    ForgeCredentialRecord,
    compile_safe_regex,
    truncate_error_message,
)
from factory_core.security import (
    GitHubAppAuthConfig,
    default_clone_url_for_repo,
    normalize_github_api_base_url,
    resolve_secret_env,
    url_origin,
    validate_api_base_origin_match,
    validate_auth_profile_exclusivity,
    validate_branch_name,
    validate_clone_url,
    validate_forge_credential_profile,
    validate_repo_slug,
)
from factory_core.security import redact_secrets as redact_secret_values
from worker_indexer.api.health import IndexerMetrics
from worker_indexer.config.settings import (
    DEFAULT_DISCOVERY_BASE_BACKOFF_SECONDS,
    DEFAULT_DISCOVERY_CONCURRENCY,
    DEFAULT_DISCOVERY_HTTP_TIMEOUT_SECONDS,
    DEFAULT_DISCOVERY_MAX_BACKOFF_SECONDS,
    DEFAULT_DISCOVERY_MAX_PAGES,
    DEFAULT_DISCOVERY_TICK_SECONDS,
)
from worker_indexer.repositories import WorkerIndexerRepository
from worker_indexer.services.github_app import (
    GITHUB_APP_PERMISSIONS_READ,
    GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN,
    DnsResolver,
    GitHubAppTokenManager,
    _SSRFValidatingAsyncTransport,
    validate_resolved_url_ips,
)

_logger = logging.getLogger(__name__)

GITHUB_DEFAULT_API_BASE = "https://api.github.com"
GITLAB_DEFAULT_API_BASE = "https://gitlab.com"
DEFAULT_GITHUB_WEBHOOK_SECRET_ENV = "GITHUB_WEBHOOK_SECRET"
DEFAULT_GITLAB_WEBHOOK_TOKEN_ENV = "GITLAB_WEBHOOK_TOKEN"
DEFAULT_DISCOVERY_BATCH_LIMIT = 100
DEFAULT_MAX_HTTP_RETRIES = 3
DEFAULT_MAX_RETRY_SLEEP_SECONDS = 30.0
DEFAULT_DISCOVERY_JITTER_FRACTION = 0.15

_LINK_NEXT_RE = re.compile(
    r'<([^>]+)>(?:\s*;\s*[^,;="]+(?:=(?:"[^"]*"|[^,;\s]+))?)*'
    r'\s*;\s*rel\s*=\s*(?:"(?:[^"]*\s)?next(?:\s[^"]*)?"|next(?=\s*[;,]|$))',
    re.IGNORECASE,
)
_POSITIVE_INT_RE = re.compile(r"\A[1-9][0-9]*\Z")
_SECONDARY_RATE_LIMIT_MARKERS: tuple[str, ...] = (
    "secondary rate limit",
    "rate limit exceeded",
    "api rate limit",
    "abuse detection",
)
_RATE_LIMIT_ABORT: contextvars.ContextVar[asyncio.Event | None] = contextvars.ContextVar(
    "_discovery_rate_limit_abort",
    default=None,
)


def _validate_gitlab_project_id(raw_id: object) -> str:
    """Strictly validate a GitLab numeric project ID (positive integer or positive digit string)."""
    if isinstance(raw_id, bool):
        raise ForgeDiscoveryError(f"Invalid GitLab project ID: {raw_id!r}")
    if isinstance(raw_id, int):
        if raw_id < 1:
            raise ForgeDiscoveryError(f"Invalid GitLab project ID: {raw_id!r}")
        return str(raw_id)
    if isinstance(raw_id, str):
        cleaned = raw_id.strip()
        if _POSITIVE_INT_RE.fullmatch(cleaned):
            return cleaned
    raise ForgeDiscoveryError(f"Invalid GitLab project ID: {raw_id!r}")


def _is_source_deleted_fk_error(exc: BaseException) -> bool:
    """Return True if exc is a PostgreSQL FK violation caused by a discovery source deleted mid-sync."""
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    exc_name = type(exc).__name__
    orig_name = type(orig).__name__ if orig is not None else ""
    is_fk = (
        isinstance(exc, IntegrityError)
        and (sqlstate == "23503" or "ForeignKeyViolation" in orig_name or "foreign key" in str(exc).lower())
    ) or "ForeignKeyViolation" in exc_name
    if not is_fk:
        return False
    detail = f"{exc} {orig or ''}".lower()
    return "discovery_source" in detail


class ForgeDiscoveryError(RuntimeError):
    """Raised when a GitHub or GitLab discovery API request fails permanently or after retries."""


class ForgeRateLimitError(ForgeDiscoveryError):
    """Raised when an upstream forge returns rate-limit throttling requiring delayed retry."""

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class DiscoveredRepo:
    """Normalized repository entry enumerated from a GitHub Organization or GitLab Group."""

    forge: DiscoveryForgeKind
    slug: str
    default_branch: str
    clone_url: str
    archived: bool
    topics: tuple[str, ...] = ()
    forge_project_id: str | None = None
    disabled: bool = False
    empty_repo: bool = False
    repository_disabled: bool = False
    pending_delete: bool = False


@dataclass(frozen=True, slots=True)
class DiscoverySyncResult:
    """Outcome summary for synchronizing a single discovery source."""

    source_id: int
    forge: DiscoveryForgeKind
    org_or_group: str
    discovered: int = 0
    registered: int = 0
    updated: int = 0
    enabled: int = 0
    disabled: int = 0
    webhooks_verified: int = 0
    webhooks_created: int = 0
    skipped_invalid: int = 0
    error: str | None = None
    rate_limited: bool = False


@dataclass(frozen=True, slots=True)
class DiscoveryCycleResult:
    """Summary of a single leader-elected discovery loop cycle."""

    acquired_lock: bool
    sources_synced: int = 0
    results: tuple[DiscoverySyncResult, ...] = ()


@dataclass(frozen=True, slots=True)
class ResolvedRequestAuth:
    """Per-request auth headers, secret values to redact, and optional cached-token invalidation callback."""

    headers: Mapping[str, str]
    redact_secrets: tuple[str, ...]
    from_cache: bool = False
    invalidate: Callable[[], None] | None = None


RequestAuthProvider = Callable[[], Awaitable[ResolvedRequestAuth]]


class ForgeAuthHeaderProvider(Protocol):
    """Extensible auth-header hook (defaults to env-var PATs; allows future GitHub App installation tokens)."""

    async def __call__(self, source: DiscoverySourceRecord) -> tuple[dict[str, str], tuple[str, ...]]:
        """Return ``(http_headers, secrets_to_redact)`` for authenticating forge API calls."""
        ...


class ForgeDiscoveryClient(Protocol):
    """Abstract forge client supporting paginated listing, eidos/ checks, and webhook verification/creation."""

    async def list_repos(
        self,
        source: DiscoverySourceRecord,
        *,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> list[DiscoveredRepo]: ...

    async def has_eidos_dir(
        self,
        source: DiscoverySourceRecord,
        repo: DiscoveredRepo,
        *,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> bool: ...

    async def ensure_push_webhook(
        self,
        source: DiscoverySourceRecord,
        repo: DiscoveredRepo,
        *,
        webhook_url: str,
        webhook_secret: str,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> str:
        """Ensure push webhook exists and is active; return 'verified', 'created', or 'updated'."""
        ...


def _redact_all(text: str, secrets: tuple[str, ...]) -> str:
    return redact_secret_values(text, secrets)


def _origin_tuple(url: str) -> tuple[str, str, int | None]:
    return url_origin(url)


def _parse_json_response(
    response: httpx.Response,
    *,
    context: str,
    redact_secrets: tuple[str, ...],
) -> object:
    try:
        return response.json()
    except ValueError as exc:
        raise ForgeDiscoveryError(
            _redact_all(f"{context} returned invalid JSON (HTTP {response.status_code}): {exc}", redact_secrets)
        ) from exc


def _parse_retry_after_seconds(headers: httpx.Headers, *, now: datetime) -> float | None:
    retry_after = (headers.get("retry-after") or "").strip()
    if retry_after:
        try:
            parsed_num: float | None = float(retry_after)
        except ValueError:
            parsed_num = None
        if parsed_num is not None:
            if math.isfinite(parsed_num):
                return max(1.0, parsed_num)
        else:
            try:
                parsed_dt = parsedate_to_datetime(retry_after)
            except (TypeError, ValueError, OverflowError):
                parsed_dt = None
            if parsed_dt is not None:
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=UTC)
                delta = (parsed_dt.astimezone(UTC) - now).total_seconds()
                if math.isfinite(delta):
                    return max(1.0, delta)
    reset_raw = (headers.get("x-ratelimit-reset") or "").strip()
    if reset_raw:
        try:
            reset_epoch = float(reset_raw)
        except ValueError:
            return None
        if not math.isfinite(reset_epoch):
            return None
        delta = reset_epoch - now.timestamp()
        if math.isfinite(delta) and delta > 0:
            return max(1.0, delta)
    return None


def _is_rate_limited(response: httpx.Response) -> bool:
    if response.status_code == 429:
        return True
    if response.status_code == 403:
        remaining = (response.headers.get("x-ratelimit-remaining") or "").strip()
        if remaining == "0":
            return True
        if response.headers.get("retry-after"):
            return True
        with contextlib.suppress(Exception):
            body_snippet = response.text[:1024].lower()
            if any(marker in body_snippet for marker in _SECONDARY_RATE_LIMIT_MARKERS):
                return True
    return False


def _extract_next_github_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    match = _LINK_NEXT_RE.search(link_header)
    return match.group(1).strip() if match else None


def _resolve_github_api_base(api_base_url: str | None) -> str:
    return normalize_github_api_base_url(api_base_url)


def _resolve_gitlab_api_base(api_base_url: str | None) -> str:
    if not api_base_url or not api_base_url.strip():
        return GITLAB_DEFAULT_API_BASE
    cleaned = api_base_url.strip().rstrip("/")
    if cleaned.endswith("/api/v4"):
        return cleaned[: -len("/api/v4")]
    return cleaned


async def _request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: Mapping[str, str],
    auth_provider: RequestAuthProvider | None = None,
    header_builder: Callable[[Mapping[str, str]], dict[str, str]] | None = None,
    on_secrets: Callable[[tuple[str, ...]], None] | None = None,
    json_body: dict[str, object] | None = None,
    params: Mapping[str, str | int] | None = None,
    expected_origin: tuple[str, str, int | None],
    redact_secrets: tuple[str, ...],
    clock: Callable[[], datetime],
    sleep_fn: Callable[[float], Awaitable[None]],
    max_retries: int = DEFAULT_MAX_HTTP_RETRIES,
    max_retry_sleep_seconds: float = DEFAULT_MAX_RETRY_SLEEP_SECONDS,
    allow_private_host: bool = False,
    allow_loopback: bool = False,
    dns_resolver: DnsResolver | None = None,
) -> httpx.Response:
    if _origin_tuple(url) != expected_origin:
        raise ForgeDiscoveryError("Refusing cross-origin forge API request.")

    transport = getattr(client, "_transport", None)
    should_check_dns = dns_resolver is not None or not isinstance(
        transport, (httpx.MockTransport, _SSRFValidatingAsyncTransport)
    )
    if should_check_dns:
        try:
            await asyncio.to_thread(
                validate_resolved_url_ips,
                url,
                allow_private_host=allow_private_host,
                allow_loopback=allow_loopback,
                resolver=dns_resolver,
            )
        except ValueError as exc:
            raise ForgeDiscoveryError(
                _redact_all(f"Blocked forge API host via DNS SSRF policy: {exc}", redact_secrets)
            ) from None

    attempt = 0
    auth_refreshed = False
    while True:
        abort_event = _RATE_LIMIT_ABORT.get()
        if abort_event is not None and abort_event.is_set():
            raise ForgeRateLimitError("Aborted discovery request after sibling rate-limit trigger.")

        resolved_auth: ResolvedRequestAuth | None = None
        if auth_provider is not None:
            resolved_auth = await auth_provider()
            if on_secrets is not None and resolved_auth.redact_secrets:
                on_secrets(resolved_auth.redact_secrets)
            req_headers = (
                header_builder(resolved_auth.headers) if header_builder is not None else dict(resolved_auth.headers)
            )
            cur_secrets = (*redact_secrets, *resolved_auth.redact_secrets)
        else:
            req_headers = header_builder(headers) if header_builder is not None else dict(headers)
            cur_secrets = redact_secrets

        try:
            response = await client.request(
                method,
                url,
                headers=req_headers,
                json=json_body,
                params=params,
                follow_redirects=False,
            )
        except httpx.TransportError as exc:
            if attempt >= max_retries:
                raise ForgeDiscoveryError(
                    _redact_all(f"Forge API transport error for {method} {url}: {exc}", cur_secrets)
                ) from exc
            delay = min(max_retry_sleep_seconds, float(2**attempt))
            attempt += 1
            await sleep_fn(delay)
            continue

        if (
            response.status_code == 401
            and resolved_auth is not None
            and resolved_auth.from_cache
            and resolved_auth.invalidate is not None
            and not auth_refreshed
        ):
            auth_refreshed = True
            resolved_auth.invalidate()
            continue

        if _is_rate_limited(response):
            retry_after = _parse_retry_after_seconds(response.headers, now=clock())
            is_secondary_403 = False
            if response.status_code == 403 and retry_after is None:
                with contextlib.suppress(Exception):
                    body_lower = response.text[:1024].lower()
                    is_secondary_403 = "secondary rate limit" in body_lower or "abuse detection" in body_lower
            if is_secondary_403:
                if abort_event is not None:
                    abort_event.set()
                raise ForgeRateLimitError(
                    _redact_all(
                        f"Forge API secondary rate limit exceeded (HTTP {response.status_code}).",
                        cur_secrets,
                    ),
                    retry_after_seconds=60.0,
                )
            if retry_after is not None and retry_after > max_retry_sleep_seconds:
                if abort_event is not None:
                    abort_event.set()
                raise ForgeRateLimitError(
                    _redact_all(
                        f"Forge API rate limit exceeded (HTTP {response.status_code}); retry after {int(retry_after)}s.",
                        cur_secrets,
                    ),
                    retry_after_seconds=retry_after,
                )
            if attempt >= max_retries:
                if abort_event is not None:
                    abort_event.set()
                raise ForgeRateLimitError(
                    _redact_all(
                        f"Forge API rate limit exceeded after {attempt + 1} attempts (HTTP {response.status_code}).",
                        cur_secrets,
                    ),
                    retry_after_seconds=retry_after,
                )
            delay = min(max_retry_sleep_seconds, retry_after if retry_after is not None else float(2**attempt))
            attempt += 1
            await sleep_fn(delay)
            continue

        if 500 <= response.status_code < 600:
            if attempt >= max_retries:
                raise ForgeDiscoveryError(
                    _redact_all(f"Forge API returned HTTP {response.status_code} for {method} {url}.", cur_secrets)
                )
            delay = min(max_retry_sleep_seconds, float(2**attempt))
            attempt += 1
            await sleep_fn(delay)
            continue

        return response


def _make_secret_collector(initial: tuple[str, ...]) -> tuple[list[str], Callable[[tuple[str, ...]], None]]:
    collected: list[str] = list(initial)
    seen: set[str] = set(initial)

    def _add(items: tuple[str, ...]) -> None:
        for item in items:
            if item and item not in seen:
                seen.add(item)
                collected.append(item)

    return collected, _add


class GitHubDiscoveryClient:
    """Paginated GitHub REST v3 discovery client with rate-limit retry and same-origin Link enforcement."""

    supports_auth_provider: bool = True

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        *,
        max_pages: int = DEFAULT_DISCOVERY_MAX_PAGES,
        max_retries: int = DEFAULT_MAX_HTTP_RETRIES,
        max_retry_sleep_seconds: float = DEFAULT_MAX_RETRY_SLEEP_SECONDS,
        clock: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        allow_private_host: bool = False,
        allow_loopback: bool = False,
        dns_resolver: DnsResolver | None = None,
    ) -> None:
        self._http = http_client
        self._max_pages = max(1, int(max_pages))
        self._max_retries = max(0, int(max_retries))
        self._max_retry_sleep_seconds = max(0.0, float(max_retry_sleep_seconds))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep_fn or asyncio.sleep
        self._allow_private_host = bool(allow_private_host)
        self._allow_loopback = bool(allow_loopback)
        self._dns_resolver = dns_resolver

    def _base_headers(self, extra: Mapping[str, str]) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            **extra,
        }

    async def list_repos(
        self,
        source: DiscoverySourceRecord,
        *,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> list[DiscoveredRepo]:
        api_base = _resolve_github_api_base(source.api_base_url)
        expected_origin = _origin_tuple(api_base)
        collected_secrets, add_secrets = _make_secret_collector(redact_secrets)
        next_url: str | None = f"{api_base}/orgs/{quote(source.org_or_group, safe='')}/repos?per_page=100&type=all"
        seen_urls: set[str] = set()
        results: list[DiscoveredRepo] = []

        for _ in range(self._max_pages):
            if not next_url:
                break
            if next_url in seen_urls:
                raise ForgeDiscoveryError("Detected repeated pagination URL from GitHub API.")
            seen_urls.add(next_url)

            resp = await _request_with_retry(
                self._http,
                "GET",
                next_url,
                headers=headers,
                auth_provider=auth_headers_provider,
                header_builder=self._base_headers,
                on_secrets=add_secrets,
                expected_origin=expected_origin,
                redact_secrets=tuple(collected_secrets),
                clock=self._clock,
                sleep_fn=self._sleep,
                max_retries=self._max_retries,
                max_retry_sleep_seconds=self._max_retry_sleep_seconds,
                allow_private_host=self._allow_private_host,
                allow_loopback=self._allow_loopback,
                dns_resolver=self._dns_resolver,
            )
            cur_secrets = tuple(collected_secrets)
            if resp.status_code != 200:
                raise ForgeDiscoveryError(
                    _redact_all(
                        f"GitHub org listing failed with HTTP {resp.status_code} for '{source.org_or_group}'.",
                        cur_secrets,
                    )
                )
            payload = _parse_json_response(
                resp,
                context=f"GitHub org listing for '{source.org_or_group}'",
                redact_secrets=cur_secrets,
            )
            if not isinstance(payload, list):
                raise ForgeDiscoveryError("Unexpected non-list response from GitHub org repos endpoint.")
            for item in payload:
                if not isinstance(item, Mapping):
                    continue
                full_name = item.get("full_name")
                if not isinstance(full_name, str) or not full_name.strip():
                    continue
                raw_branch = item.get("default_branch")
                default_branch = raw_branch.strip() if isinstance(raw_branch, str) and raw_branch.strip() else "main"
                raw_clone = item.get("clone_url")
                if isinstance(raw_clone, str) and raw_clone.strip():
                    clone_url = raw_clone.strip()
                else:
                    try:
                        clone_url = default_clone_url_for_repo("github", full_name) or ""
                    except ValueError:
                        clone_url = ""
                raw_topics = item.get("topics")
                topics = (
                    tuple(str(t).strip().lower() for t in raw_topics if isinstance(t, str) and t.strip())
                    if isinstance(raw_topics, list)
                    else ()
                )
                results.append(
                    DiscoveredRepo(
                        forge="github",
                        slug=full_name.strip().strip("/").lower(),
                        default_branch=default_branch,
                        clone_url=clone_url,
                        archived=bool(item.get("archived", False)),
                        topics=topics,
                        disabled=bool(item.get("disabled", False)),
                        empty_repo=bool(item.get("empty_repo", False)),
                    )
                )
            candidate_next = _extract_next_github_link(resp.headers.get("link"))
            if candidate_next and _origin_tuple(candidate_next) != expected_origin:
                raise ForgeDiscoveryError("Refusing cross-origin pagination Link header from GitHub API.")
            next_url = candidate_next
        else:
            if next_url is not None:
                raise ForgeDiscoveryError(
                    f"GitHub pagination exceeded max_pages={self._max_pages} for '{source.org_or_group}'."
                )

        return results

    async def has_eidos_dir(
        self,
        source: DiscoverySourceRecord,
        repo: DiscoveredRepo,
        *,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> bool:
        api_base = _resolve_github_api_base(source.api_base_url)
        expected_origin = _origin_tuple(api_base)
        collected_secrets, add_secrets = _make_secret_collector(redact_secrets)
        url = f"{api_base}/repos/{repo.slug}/contents/eidos"
        resp = await _request_with_retry(
            self._http,
            "GET",
            url,
            headers=headers,
            auth_provider=auth_headers_provider,
            header_builder=self._base_headers,
            on_secrets=add_secrets,
            params={"ref": repo.default_branch},
            expected_origin=expected_origin,
            redact_secrets=tuple(collected_secrets),
            clock=self._clock,
            sleep_fn=self._sleep,
            max_retries=self._max_retries,
            max_retry_sleep_seconds=self._max_retry_sleep_seconds,
            allow_private_host=self._allow_private_host,
            allow_loopback=self._allow_loopback,
            dns_resolver=self._dns_resolver,
        )
        cur_secrets = tuple(collected_secrets)
        if resp.status_code == 200:
            body = _parse_json_response(
                resp,
                context=f"GitHub eidos/ check for '{repo.slug}'",
                redact_secrets=cur_secrets,
            )
            return isinstance(body, list)
        if resp.status_code == 404:
            return False
        raise ForgeDiscoveryError(
            _redact_all(
                f"GitHub eidos/ check failed with HTTP {resp.status_code} for '{repo.slug}'.",
                cur_secrets,
            )
        )

    async def ensure_push_webhook(
        self,
        source: DiscoverySourceRecord,
        repo: DiscoveredRepo,
        *,
        webhook_url: str,
        webhook_secret: str,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> str:
        api_base = _resolve_github_api_base(source.api_base_url)
        expected_origin = _origin_tuple(api_base)
        collected_secrets, add_secrets = _make_secret_collector((*redact_secrets, webhook_secret))
        list_url = f"{api_base}/repos/{repo.slug}/hooks"
        resp = await _request_with_retry(
            self._http,
            "GET",
            list_url,
            headers=headers,
            auth_provider=auth_headers_provider,
            header_builder=self._base_headers,
            on_secrets=add_secrets,
            params={"per_page": 100},
            expected_origin=expected_origin,
            redact_secrets=tuple(collected_secrets),
            clock=self._clock,
            sleep_fn=self._sleep,
            max_retries=self._max_retries,
            max_retry_sleep_seconds=self._max_retry_sleep_seconds,
            allow_private_host=self._allow_private_host,
            allow_loopback=self._allow_loopback,
            dns_resolver=self._dns_resolver,
        )
        cur_secrets = tuple(collected_secrets)
        if resp.status_code != 200:
            raise ForgeDiscoveryError(
                _redact_all(
                    f"GitHub webhook list failed with HTTP {resp.status_code} for '{repo.slug}'.",
                    cur_secrets,
                )
            )
        hooks = _parse_json_response(
            resp,
            context=f"GitHub webhook list for '{repo.slug}'",
            redact_secrets=cur_secrets,
        )
        if isinstance(hooks, list):
            for hook in hooks:
                if not isinstance(hook, Mapping):
                    continue
                cfg = hook.get("config")
                if not isinstance(cfg, Mapping):
                    continue
                if str(cfg.get("url") or "").rstrip("/") != webhook_url.rstrip("/"):
                    continue
                events = hook.get("events")
                events_iter = events if isinstance(events, list) else ()
                has_push = "push" in events_iter
                content_type = str(cfg.get("content_type") or "").strip().lower()
                insecure_ssl = cfg.get("insecure_ssl")
                ssl_secure = insecure_ssl in ("0", 0, False, None)
                if hook.get("active") is True and has_push and content_type == "json" and ssl_secure:
                    return "verified"
                hook_id = hook.get("id")
                if not isinstance(hook_id, int) or isinstance(hook_id, bool) or hook_id <= 0:
                    continue
                merged_events = sorted({str(e) for e in events_iter if isinstance(e, str)} | {"push"})
                patch_resp = await _request_with_retry(
                    self._http,
                    "PATCH",
                    f"{list_url}/{hook_id}",
                    headers=headers,
                    auth_provider=auth_headers_provider,
                    header_builder=self._base_headers,
                    on_secrets=add_secrets,
                    json_body={
                        "active": True,
                        "events": merged_events,
                        "config": {
                            "url": webhook_url,
                            "content_type": "json",
                            "secret": webhook_secret,
                            "insecure_ssl": "0",
                        },
                    },
                    expected_origin=expected_origin,
                    redact_secrets=tuple(collected_secrets),
                    clock=self._clock,
                    sleep_fn=self._sleep,
                    max_retries=self._max_retries,
                    max_retry_sleep_seconds=self._max_retry_sleep_seconds,
                )
                if patch_resp.status_code not in (200, 201):
                    raise ForgeDiscoveryError(
                        _redact_all(
                            f"GitHub webhook update failed with HTTP {patch_resp.status_code} for '{repo.slug}'.",
                            tuple(collected_secrets),
                        )
                    )
                return "updated"

        create_resp = await _request_with_retry(
            self._http,
            "POST",
            list_url,
            headers=headers,
            auth_provider=auth_headers_provider,
            header_builder=self._base_headers,
            on_secrets=add_secrets,
            json_body={
                "name": "web",
                "active": True,
                "events": ["push"],
                "config": {
                    "url": webhook_url,
                    "content_type": "json",
                    "secret": webhook_secret,
                    "insecure_ssl": "0",
                },
            },
            expected_origin=expected_origin,
            redact_secrets=tuple(collected_secrets),
            clock=self._clock,
            sleep_fn=self._sleep,
            max_retries=0,
            max_retry_sleep_seconds=self._max_retry_sleep_seconds,
            allow_private_host=self._allow_private_host,
            allow_loopback=self._allow_loopback,
            dns_resolver=self._dns_resolver,
        )
        if create_resp.status_code not in (200, 201):
            raise ForgeDiscoveryError(
                _redact_all(
                    f"GitHub webhook creation failed with HTTP {create_resp.status_code} for '{repo.slug}'.",
                    tuple(collected_secrets),
                )
            )
        return "created"


class GitLabDiscoveryClient:
    """Paginated GitLab REST v4 discovery client supporting nested subgroups and push hook provisioning."""

    supports_auth_provider: bool = True

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        *,
        max_pages: int = DEFAULT_DISCOVERY_MAX_PAGES,
        max_retries: int = DEFAULT_MAX_HTTP_RETRIES,
        max_retry_sleep_seconds: float = DEFAULT_MAX_RETRY_SLEEP_SECONDS,
        clock: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        allow_private_host: bool = False,
        allow_loopback: bool = False,
        dns_resolver: DnsResolver | None = None,
    ) -> None:
        self._http = http_client
        self._max_pages = max(1, int(max_pages))
        self._max_retries = max(0, int(max_retries))
        self._max_retry_sleep_seconds = max(0.0, float(max_retry_sleep_seconds))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep_fn or asyncio.sleep
        self._allow_private_host = bool(allow_private_host)
        self._allow_loopback = bool(allow_loopback)
        self._dns_resolver = dns_resolver

    async def list_repos(
        self,
        source: DiscoverySourceRecord,
        *,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> list[DiscoveredRepo]:
        api_base = _resolve_gitlab_api_base(source.api_base_url)
        expected_origin = _origin_tuple(api_base)
        collected_secrets, add_secrets = _make_secret_collector(redact_secrets)
        encoded_group = quote(source.org_or_group, safe="")
        base_url = f"{api_base}/api/v4/groups/{encoded_group}/projects"
        page = 1
        results: list[DiscoveredRepo] = []

        for _ in range(self._max_pages):
            resp = await _request_with_retry(
                self._http,
                "GET",
                base_url,
                headers=headers,
                auth_provider=auth_headers_provider,
                on_secrets=add_secrets,
                params={
                    "include_subgroups": "true",
                    "with_shared": "false",
                    "per_page": 100,
                    "page": page,
                },
                expected_origin=expected_origin,
                redact_secrets=tuple(collected_secrets),
                clock=self._clock,
                sleep_fn=self._sleep,
                max_retries=self._max_retries,
                max_retry_sleep_seconds=self._max_retry_sleep_seconds,
                allow_private_host=self._allow_private_host,
                allow_loopback=self._allow_loopback,
                dns_resolver=self._dns_resolver,
            )
            cur_secrets = tuple(collected_secrets)
            if resp.status_code != 200:
                raise ForgeDiscoveryError(
                    _redact_all(
                        f"GitLab group listing failed with HTTP {resp.status_code} for '{source.org_or_group}'.",
                        cur_secrets,
                    )
                )
            payload = _parse_json_response(
                resp,
                context=f"GitLab group listing for '{source.org_or_group}'",
                redact_secrets=cur_secrets,
            )
            if not isinstance(payload, list):
                raise ForgeDiscoveryError("Unexpected non-list response from GitLab group projects endpoint.")
            for item in payload:
                if not isinstance(item, Mapping):
                    continue
                path_ns = item.get("path_with_namespace")
                if not isinstance(path_ns, str) or not path_ns.strip():
                    continue
                raw_branch = item.get("default_branch")
                default_branch = raw_branch.strip() if isinstance(raw_branch, str) and raw_branch.strip() else "main"
                raw_clone = item.get("http_url_to_repo")
                if isinstance(raw_clone, str) and raw_clone.strip():
                    clone_url = raw_clone.strip()
                else:
                    try:
                        clone_url = default_clone_url_for_repo("gitlab", path_ns) or ""
                    except ValueError:
                        clone_url = ""
                raw_topics = item.get("topics")
                if not isinstance(raw_topics, list):
                    raw_topics = item.get("tag_list")
                topics = (
                    tuple(str(t).strip().lower() for t in raw_topics if isinstance(t, str) and t.strip())
                    if isinstance(raw_topics, list)
                    else ()
                )
                project_id = item.get("id")
                validated_project_id = _validate_gitlab_project_id(project_id) if project_id is not None else None
                repo_access = item.get("repository_access_level")
                repository_disabled = isinstance(repo_access, str) and repo_access.strip().lower() == "disabled"
                pending_delete = bool(
                    item.get("pending_delete", False)
                    or item.get("marked_for_deletion_on")
                    or item.get("marked_for_deletion_at")
                )
                results.append(
                    DiscoveredRepo(
                        forge="gitlab",
                        slug=path_ns.strip().strip("/").lower(),
                        default_branch=default_branch,
                        clone_url=clone_url,
                        archived=bool(item.get("archived", False)),
                        topics=topics,
                        forge_project_id=validated_project_id,
                        disabled=bool(item.get("disabled", False)),
                        empty_repo=bool(item.get("empty_repo", False)),
                        repository_disabled=repository_disabled,
                        pending_delete=pending_delete,
                    )
                )
            next_page_raw = (resp.headers.get("x-next-page") or "").strip()
            if not next_page_raw:
                break
            if not _POSITIVE_INT_RE.fullmatch(next_page_raw):
                raise ForgeDiscoveryError(f"Invalid X-Next-Page header from GitLab API: {next_page_raw!r}.")
            next_page = int(next_page_raw)
            if next_page <= page:
                raise ForgeDiscoveryError("Non-advancing X-Next-Page pagination header from GitLab API.")
            page = next_page
        else:
            raise ForgeDiscoveryError(
                f"GitLab pagination exceeded max_pages={self._max_pages} for '{source.org_or_group}'."
            )

        return results

    def _project_ref(self, repo: DiscoveredRepo) -> str:
        if repo.forge_project_id is not None:
            return _validate_gitlab_project_id(repo.forge_project_id)
        try:
            safe_slug = validate_repo_slug(repo.slug)
        except ValueError as exc:
            raise ForgeDiscoveryError(f"Invalid GitLab project slug: {exc}") from None
        return quote(safe_slug, safe="")

    async def has_eidos_dir(
        self,
        source: DiscoverySourceRecord,
        repo: DiscoveredRepo,
        *,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> bool:
        api_base = _resolve_gitlab_api_base(source.api_base_url)
        expected_origin = _origin_tuple(api_base)
        collected_secrets, add_secrets = _make_secret_collector(redact_secrets)
        url = f"{api_base}/api/v4/projects/{self._project_ref(repo)}/repository/tree"
        resp = await _request_with_retry(
            self._http,
            "GET",
            url,
            headers=headers,
            auth_provider=auth_headers_provider,
            on_secrets=add_secrets,
            params={"path": "eidos", "ref": repo.default_branch, "per_page": 1},
            expected_origin=expected_origin,
            redact_secrets=tuple(collected_secrets),
            clock=self._clock,
            sleep_fn=self._sleep,
            max_retries=self._max_retries,
            max_retry_sleep_seconds=self._max_retry_sleep_seconds,
            allow_private_host=self._allow_private_host,
            allow_loopback=self._allow_loopback,
            dns_resolver=self._dns_resolver,
        )
        cur_secrets = tuple(collected_secrets)
        if resp.status_code == 200:
            body = _parse_json_response(
                resp,
                context=f"GitLab eidos/ check for '{repo.slug}'",
                redact_secrets=cur_secrets,
            )
            return isinstance(body, list) and len(body) > 0
        if resp.status_code == 404:
            return False
        raise ForgeDiscoveryError(
            _redact_all(
                f"GitLab eidos/ check failed with HTTP {resp.status_code} for '{repo.slug}'.",
                cur_secrets,
            )
        )

    async def ensure_push_webhook(
        self,
        source: DiscoverySourceRecord,
        repo: DiscoveredRepo,
        *,
        webhook_url: str,
        webhook_secret: str,
        headers: Mapping[str, str],
        redact_secrets: tuple[str, ...],
        auth_headers_provider: RequestAuthProvider | None = None,
    ) -> str:
        api_base = _resolve_gitlab_api_base(source.api_base_url)
        expected_origin = _origin_tuple(api_base)
        collected_secrets, add_secrets = _make_secret_collector((*redact_secrets, webhook_secret))
        hooks_url = f"{api_base}/api/v4/projects/{self._project_ref(repo)}/hooks"
        resp = await _request_with_retry(
            self._http,
            "GET",
            hooks_url,
            headers=headers,
            auth_provider=auth_headers_provider,
            on_secrets=add_secrets,
            params={"per_page": 100},
            expected_origin=expected_origin,
            redact_secrets=tuple(collected_secrets),
            clock=self._clock,
            sleep_fn=self._sleep,
            max_retries=self._max_retries,
            max_retry_sleep_seconds=self._max_retry_sleep_seconds,
            allow_private_host=self._allow_private_host,
            allow_loopback=self._allow_loopback,
            dns_resolver=self._dns_resolver,
        )
        cur_secrets = tuple(collected_secrets)
        if resp.status_code != 200:
            raise ForgeDiscoveryError(
                _redact_all(
                    f"GitLab webhook list failed with HTTP {resp.status_code} for '{repo.slug}'.",
                    cur_secrets,
                )
            )
        hooks = _parse_json_response(
            resp,
            context=f"GitLab webhook list for '{repo.slug}'",
            redact_secrets=cur_secrets,
        )
        if isinstance(hooks, list):
            for hook in hooks:
                if not isinstance(hook, Mapping):
                    continue
                if str(hook.get("url") or "").rstrip("/") != webhook_url.rstrip("/"):
                    continue
                if hook.get("push_events") is True and hook.get("enable_ssl_verification") is True:
                    return "verified"
                hook_id = hook.get("id")
                if not isinstance(hook_id, int) or isinstance(hook_id, bool) or hook_id <= 0:
                    continue
                update_resp = await _request_with_retry(
                    self._http,
                    "PUT",
                    f"{hooks_url}/{hook_id}",
                    headers=headers,
                    auth_provider=auth_headers_provider,
                    on_secrets=add_secrets,
                    json_body={
                        "url": webhook_url,
                        "token": webhook_secret,
                        "push_events": True,
                        "enable_ssl_verification": True,
                    },
                    expected_origin=expected_origin,
                    redact_secrets=tuple(collected_secrets),
                    clock=self._clock,
                    sleep_fn=self._sleep,
                    max_retries=self._max_retries,
                    max_retry_sleep_seconds=self._max_retry_sleep_seconds,
                )
                if update_resp.status_code not in (200, 201):
                    raise ForgeDiscoveryError(
                        _redact_all(
                            f"GitLab webhook update failed with HTTP {update_resp.status_code} for '{repo.slug}'.",
                            tuple(collected_secrets),
                        )
                    )
                return "updated"

        create_resp = await _request_with_retry(
            self._http,
            "POST",
            hooks_url,
            headers=headers,
            auth_provider=auth_headers_provider,
            on_secrets=add_secrets,
            json_body={
                "url": webhook_url,
                "token": webhook_secret,
                "push_events": True,
                "enable_ssl_verification": True,
            },
            expected_origin=expected_origin,
            redact_secrets=tuple(collected_secrets),
            clock=self._clock,
            sleep_fn=self._sleep,
            max_retries=0,
            max_retry_sleep_seconds=self._max_retry_sleep_seconds,
            allow_private_host=self._allow_private_host,
            allow_loopback=self._allow_loopback,
            dns_resolver=self._dns_resolver,
        )
        if create_resp.status_code not in (200, 201):
            raise ForgeDiscoveryError(
                _redact_all(
                    f"GitLab webhook creation failed with HTTP {create_resp.status_code} for '{repo.slug}'.",
                    tuple(collected_secrets),
                )
            )
        return "created"


class DiscoveryRunner:
    """Leader-elected periodic GitHub Org and GitLab Group repository auto-discovery coordinator."""

    def __init__(
        self,
        *,
        state_store: WorkerIndexerRepository,
        metrics: IndexerMetrics | None = None,
        http_client: httpx.AsyncClient | None = None,
        github_client: ForgeDiscoveryClient | None = None,
        gitlab_client: ForgeDiscoveryClient | None = None,
        auth_header_provider: ForgeAuthHeaderProvider | None = None,
        github_app_token_manager: GitHubAppTokenManager | None = None,
        allowed_secret_envs: frozenset[str] | None = None,
        allowed_secret_file_dirs: Sequence[str | Path] | None = None,
        host_env: Mapping[str, str] | None = None,
        allow_private_clone_hosts: bool = False,
        allow_loopback_clone_hosts: bool = False,
        discovery_concurrency: int = DEFAULT_DISCOVERY_CONCURRENCY,
        http_timeout_seconds: float = DEFAULT_DISCOVERY_HTTP_TIMEOUT_SECONDS,
        max_pages: int = DEFAULT_DISCOVERY_MAX_PAGES,
        base_backoff_seconds: int = DEFAULT_DISCOVERY_BASE_BACKOFF_SECONDS,
        max_backoff_seconds: int = DEFAULT_DISCOVERY_MAX_BACKOFF_SECONDS,
        batch_limit: int = DEFAULT_DISCOVERY_BATCH_LIMIT,
        jitter_fraction: float = DEFAULT_DISCOVERY_JITTER_FRACTION,
        leader_lock_key: int = DISCOVERY_LEADER_LOCK_KEY,
        clock: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        rng: random.Random | None = None,
        dns_resolver: DnsResolver | None = None,
    ) -> None:
        if discovery_concurrency < 1:
            raise ValueError("discovery_concurrency must be >= 1.")
        self.state_store = state_store
        self.metrics = metrics
        self._allow_private_clone_hosts = bool(allow_private_clone_hosts)
        self._allow_loopback_clone_hosts = bool(allow_loopback_clone_hosts)
        self._dns_resolver = dns_resolver
        self._owns_http = http_client is None and (github_client is None or gitlab_client is None)
        self._http = http_client or (
            httpx.AsyncClient(
                timeout=max(1.0, float(http_timeout_seconds)),
                follow_redirects=False,
                trust_env=False,
                transport=_SSRFValidatingAsyncTransport(
                    allow_private_host=self._allow_private_clone_hosts,
                    allow_loopback=self._allow_loopback_clone_hosts,
                    resolver=dns_resolver,
                ),
            )
            if self._owns_http
            else None
        )
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep_fn or asyncio.sleep
        self._rng: random.Random = rng or random.SystemRandom()

        if github_client is not None:
            self._github_client: ForgeDiscoveryClient = github_client
        else:
            assert self._http is not None
            self._github_client = GitHubDiscoveryClient(
                self._http,
                max_pages=max_pages,
                clock=self._clock,
                sleep_fn=self._sleep,
                allow_private_host=self._allow_private_clone_hosts,
                allow_loopback=self._allow_loopback_clone_hosts,
                dns_resolver=dns_resolver,
            )
        if gitlab_client is not None:
            self._gitlab_client: ForgeDiscoveryClient = gitlab_client
        else:
            assert self._http is not None
            self._gitlab_client = GitLabDiscoveryClient(
                self._http,
                max_pages=max_pages,
                clock=self._clock,
                sleep_fn=self._sleep,
                allow_private_host=self._allow_private_clone_hosts,
                allow_loopback=self._allow_loopback_clone_hosts,
                dns_resolver=dns_resolver,
            )
        self._auth_header_provider = auth_header_provider
        self._github_app_token_manager = github_app_token_manager
        self._owns_token_manager = False
        self._allowed_secret_envs = allowed_secret_envs
        self._allowed_secret_file_dirs = allowed_secret_file_dirs
        self._host_env = host_env
        self._http_timeout_seconds = max(1.0, float(http_timeout_seconds))
        self.discovery_concurrency = int(discovery_concurrency)
        self.base_backoff_seconds = max(1, int(base_backoff_seconds))
        self.max_backoff_seconds = max(self.base_backoff_seconds, int(max_backoff_seconds))
        self.batch_limit = max(1, int(batch_limit))
        self.jitter_fraction = max(0.0, float(jitter_fraction))
        self.leader_lock_key = int(leader_lock_key)

    async def aclose(self) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
        if self._owns_token_manager and self._github_app_token_manager is not None:
            self._github_app_token_manager.close()

    def _get_token_manager(self) -> GitHubAppTokenManager:
        if self._github_app_token_manager is None:
            self._github_app_token_manager = GitHubAppTokenManager(
                allowed_secret_envs=self._allowed_secret_envs,
                allowed_secret_file_dirs=self._allowed_secret_file_dirs,
                host_env=self._host_env,
                timeout_seconds=self._http_timeout_seconds,
                allow_private_host=self._allow_private_clone_hosts,
                allow_loopback=self._allow_loopback_clone_hosts,
            )
            self._owns_token_manager = True
        return self._github_app_token_manager

    def _now(self) -> datetime:
        now = self._clock()
        return now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)

    def _next_interval_at(self, source: DiscoverySourceRecord, now: datetime) -> datetime | None:
        if source.sync_interval_seconds <= 0:
            return None
        jitter = (
            self._rng.uniform(0.0, source.sync_interval_seconds * self.jitter_fraction)
            if self.jitter_fraction > 0
            else 0.0
        )
        return now + timedelta(seconds=float(source.sync_interval_seconds) + jitter)

    def _backoff_at(
        self, source: DiscoverySourceRecord, now: datetime, *, retry_after: float | None = None
    ) -> datetime:
        exponent = min(max(0, source.sync_failure_count), 10)
        computed = min(float(self.max_backoff_seconds), float(self.base_backoff_seconds * (2**exponent)))
        if retry_after is not None and math.isfinite(retry_after):
            computed = max(computed, min(float(self.max_backoff_seconds), float(retry_after)))
        jitter = self._rng.uniform(0.0, computed * self.jitter_fraction) if self.jitter_fraction > 0 else 0.0
        return now + timedelta(seconds=min(float(self.max_backoff_seconds), computed + jitter))

    def _client_for(self, forge: DiscoveryForgeKind) -> ForgeDiscoveryClient:
        return self._github_client if forge == "github" else self._gitlab_client

    async def _resolve_credential_profile(self, source: DiscoverySourceRecord) -> ForgeCredentialRecord | None:
        if source.credential_profile_id is None:
            return None
        profile = await self.state_store.get_forge_credential(source.credential_profile_id)
        if profile is None:
            raise ForgeDiscoveryError(
                f"Credential profile {source.credential_profile_id} referenced by discovery source "
                f"{source.id} was not found."
            )
        validate_auth_profile_exclusivity(
            forge=source.forge,
            credential_profile_id=source.credential_profile_id,
            credential_profile_forge=profile.forge,
            token_env=source.token_env,
        )
        return profile

    async def _resolve_auth_headers(self, source: DiscoverySourceRecord) -> tuple[dict[str, str], tuple[str, ...]]:
        if self._auth_header_provider is not None:
            return await self._auth_header_provider(source)
        if not source.token_env:
            return {}, ()
        token = resolve_secret_env(
            source.token_env,
            host_env=self._host_env,
            allowed_envs=self._allowed_secret_envs,
        )
        if source.forge == "github":
            return {"Authorization": f"Bearer {token}"}, (token,)
        return {"PRIVATE-TOKEN": token}, (token,)

    async def _resolve_source_auth(
        self,
        source: DiscoverySourceRecord,
        *,
        credential_profile: ForgeCredentialRecord | None,
        effective_api_base: str | None,
        defer_app_token_mint: bool = False,
    ) -> tuple[dict[str, str], tuple[str, ...], GitHubAppAuthConfig | None, str | None, bool]:
        if self._auth_header_provider is not None:
            headers, secrets = await self._auth_header_provider(source)
            return headers, secrets, None, None, False
        if credential_profile is not None:
            norm_api_base, norm_token_env, app_cfg = validate_forge_credential_profile(
                forge=credential_profile.forge,
                auth_kind=credential_profile.auth_kind,
                api_base_url=credential_profile.api_base_url,
                token_env=credential_profile.token_env,
                app_id=credential_profile.github_app_id,
                installation_id=credential_profile.github_app_installation_id,
                private_key_env=credential_profile.github_app_private_key_env,
                private_key_file=credential_profile.github_app_private_key_file,
                allowed_envs=self._allowed_secret_envs,
                allowed_secret_file_dirs=self._allowed_secret_file_dirs,
                allow_private_host=self._allow_private_clone_hosts,
                allow_loopback=self._allow_loopback_clone_hosts,
            )
            validate_api_base_origin_match(
                forge=source.forge,
                source_api_base_url=source.api_base_url,
                profile_api_base_url=norm_api_base,
            )
            if app_cfg is not None:
                token_api_base = _resolve_github_api_base(norm_api_base or effective_api_base)
                if defer_app_token_mint:
                    return {}, (), app_cfg, token_api_base, False
                token, from_cache = await asyncio.to_thread(
                    self._get_token_manager().get_installation_token,
                    app_cfg,
                    api_base_url=token_api_base,
                )
                return {"Authorization": f"Bearer {token}"}, (token,), app_cfg, token_api_base, from_cache
            assert norm_token_env is not None
            token = resolve_secret_env(
                norm_token_env,
                host_env=self._host_env,
                allowed_envs=self._allowed_secret_envs,
            )
            if source.forge == "github":
                return {"Authorization": f"Bearer {token}"}, (token,), None, None, False
            return {"PRIVATE-TOKEN": token}, (token,), None, None, False
        headers, secrets = await self._resolve_auth_headers(source)
        return headers, secrets, None, None, False

    def _resolve_webhook_auth_headers(
        self,
        source: DiscoverySourceRecord,
        *,
        fallback_headers: Mapping[str, str],
        fallback_redact_secrets: tuple[str, ...],
    ) -> tuple[dict[str, str] | None, tuple[str, ...], str | None]:
        """Use least-privilege webhook_token_env strictly when set (fail closed); else reuse discovery auth."""
        if not source.webhook_token_env:
            return dict(fallback_headers), fallback_redact_secrets, None
        try:
            wh_token = resolve_secret_env(
                source.webhook_token_env,
                host_env=self._host_env,
                allowed_envs=self._allowed_secret_envs,
            )
        except (KeyError, ValueError) as exc:
            return None, fallback_redact_secrets, f"Webhook token env '{source.webhook_token_env}' unavailable: {exc}"
        wh_headers = (
            {"Authorization": f"Bearer {wh_token}"} if source.forge == "github" else {"PRIVATE-TOKEN": wh_token}
        )
        return wh_headers, (*fallback_redact_secrets, wh_token), None

    def _resolve_webhook_secret(self, source: DiscoverySourceRecord) -> tuple[str | None, str | None]:
        default_env = (
            DEFAULT_GITHUB_WEBHOOK_SECRET_ENV if source.forge == "github" else DEFAULT_GITLAB_WEBHOOK_TOKEN_ENV
        )
        env_name = source.webhook_secret_env or default_env
        try:
            secret = resolve_secret_env(
                env_name,
                host_env=self._host_env,
                allowed_envs=self._allowed_secret_envs,
            )
            return secret, None
        except (KeyError, ValueError) as exc:
            return None, f"Webhook secret env '{env_name}' unavailable: {exc}"

    async def sync_source(self, source: DiscoverySourceRecord) -> DiscoverySyncResult:
        """Synchronize one discovery source: enumerate, filter, upsert/enqueue, safe auto-disable, webhooks."""
        clear_before = source.sync_requested_at
        seen_secrets, add_secrets = _make_secret_collector(())
        client = self._client_for(source.forge)
        actor = f"discovery-source:{source.id}"
        effective_source = source
        app_cfg: GitHubAppAuthConfig | None = None
        token_api_base: str | None = None
        discovery_auth_provider: RequestAuthProvider | None = None
        webhook_app_auth_provider: RequestAuthProvider | None = None
        headers: dict[str, str] = {}

        try:
            credential_profile = await self._resolve_credential_profile(source)
            raw_effective_api_base = source.api_base_url or (
                credential_profile.api_base_url if credential_profile is not None else None
            )
            effective_api_base: str | None = None
            if raw_effective_api_base:
                validated_api_base = validate_clone_url(
                    raw_effective_api_base,
                    allow_local_paths=False,
                    allow_private_host=self._allow_private_clone_hosts,
                    allow_loopback=self._allow_loopback_clone_hosts,
                )
                effective_api_base = (
                    _resolve_github_api_base(validated_api_base)
                    if source.forge == "github"
                    else _resolve_gitlab_api_base(validated_api_base)
                )
            include_re = compile_safe_regex(source.include_regex, label="include_regex")
            exclude_re = compile_safe_regex(source.exclude_regex, label="exclude_regex")
            supports_provider = bool(getattr(client, "supports_auth_provider", False))
            headers, initial_secrets, app_cfg, token_api_base, _token_from_cache = await self._resolve_source_auth(
                source,
                credential_profile=credential_profile,
                effective_api_base=effective_api_base,
                defer_app_token_mint=supports_provider,
            )
            add_secrets(initial_secrets)
            if token_api_base is not None:
                effective_api_base = token_api_base
            if effective_api_base != source.api_base_url:
                effective_source = replace(source, api_base_url=effective_api_base)
            if app_cfg is not None and token_api_base is not None:
                mgr = self._get_token_manager()
                pinned_app_cfg = app_cfg
                pinned_api_base = token_api_base

                def _make_gh_app_provider(perms: Mapping[str, str]) -> RequestAuthProvider:
                    async def _provider() -> ResolvedRequestAuth:
                        tok, from_cache = await asyncio.to_thread(
                            mgr.get_installation_token,
                            pinned_app_cfg,
                            api_base_url=pinned_api_base,
                            permissions=perms,
                        )
                        add_secrets((tok,))
                        return ResolvedRequestAuth(
                            headers={"Authorization": f"Bearer {tok}"},
                            redact_secrets=(tok,),
                            from_cache=from_cache,
                            invalidate=lambda expected=tok: mgr.invalidate(
                                pinned_app_cfg,
                                api_base_url=pinned_api_base,
                                expected_token=expected,
                                permissions=perms,
                            ),
                        )

                    return _provider

                discovery_auth_provider = _make_gh_app_provider(GITHUB_APP_PERMISSIONS_READ)
                webhook_app_auth_provider = _make_gh_app_provider(GITHUB_APP_PERMISSIONS_WEBHOOK_ADMIN)
            enumerated = await client.list_repos(
                effective_source,
                headers=headers,
                redact_secrets=tuple(seen_secrets),
                auth_headers_provider=discovery_auth_provider,
            )
        except ForgeRateLimitError as exc:
            msg = truncate_error_message(_redact_all(str(exc), tuple(seen_secrets)))
            finished_at = self._now()
            next_at = self._backoff_at(source, finished_at, retry_after=exc.retry_after_seconds)
            await self.state_store.record_discovery_source_sync_result(
                source.id,
                synced_at=finished_at,
                next_sync_at=next_at,
                discovered_count=0,
                registered_count=0,
                disabled_count=0,
                error=msg,
                failed=True,
                clear_sync_request_before=clear_before,
            )
            if self.metrics is not None:
                self.metrics.discovery_sources_synced.inc(forge=source.forge, outcome="rate_limited")
            return DiscoverySyncResult(
                source_id=source.id,
                forge=source.forge,
                org_or_group=source.org_or_group,
                error=msg,
                rate_limited=True,
            )
        except Exception as exc:
            msg = truncate_error_message(_redact_all(str(exc) or exc.__class__.__name__, tuple(seen_secrets)))
            finished_at = self._now()
            next_at = self._backoff_at(source, finished_at)
            await self.state_store.record_discovery_source_sync_result(
                source.id,
                synced_at=finished_at,
                next_sync_at=next_at,
                discovered_count=0,
                registered_count=0,
                disabled_count=0,
                error=msg,
                failed=True,
                clear_sync_request_before=clear_before,
            )
            if self.metrics is not None:
                self.metrics.discovery_sources_synced.inc(forge=source.forge, outcome="error")
            return DiscoverySyncResult(
                source_id=source.id,
                forge=source.forge,
                org_or_group=source.org_or_group,
                error=msg,
            )

        matched_repos: list[DiscoveredRepo] = []
        registered = 0
        updated = 0
        enabled_count = 0
        disabled = 0
        skipped_invalid = 0

        try:
            topic_set = frozenset(t.strip().lower() for t in source.topic_filter if t.strip())
            candidates: list[DiscoveredRepo] = []
            seen_candidate_slugs: set[str] = set()
            for item in enumerated:
                if item.archived or item.disabled or item.pending_delete or item.empty_repo or item.repository_disabled:
                    continue
                try:
                    norm_slug = validate_repo_slug(item.slug)
                    norm_branch = validate_branch_name(item.default_branch)
                    valid_clone = validate_clone_url(
                        item.clone_url,
                        forge=source.forge,
                        allow_local_paths=False,
                        allow_private_host=self._allow_private_clone_hosts,
                        allow_loopback=self._allow_loopback_clone_hosts,
                    )
                    norm_project_id = (
                        _validate_gitlab_project_id(item.forge_project_id)
                        if item.forge == "gitlab" and item.forge_project_id is not None
                        else item.forge_project_id
                    )
                except (ValueError, ForgeDiscoveryError) as exc:
                    _logger.warning("Skipping invalid discovered repo '%s': %s", item.slug, exc)
                    skipped_invalid += 1
                    continue
                if len(norm_slug) > MAX_DISCOVERY_REGEX_TARGET_LEN:
                    skipped_invalid += 1
                    continue
                if norm_slug in seen_candidate_slugs:
                    continue
                seen_candidate_slugs.add(norm_slug)
                if topic_set and topic_set.isdisjoint(item.topics):
                    continue
                if include_re is not None and include_re.search(norm_slug) is None:
                    continue
                if exclude_re is not None and exclude_re.search(norm_slug) is not None:
                    continue
                candidates.append(
                    DiscoveredRepo(
                        forge=item.forge,
                        slug=norm_slug,
                        default_branch=norm_branch,
                        clone_url=valid_clone,
                        archived=False,
                        topics=item.topics,
                        forge_project_id=norm_project_id,
                    )
                )

            # Bounded-concurrency eidos/ directory verification with shared rate-limit abort signal.
            semaphore = asyncio.Semaphore(self.discovery_concurrency)
            check_errors: list[str] = []
            rate_limited = False
            rate_limit_retry_after: float | None = None

            if source.require_eidos_dir and candidates:
                eidos_abort = asyncio.Event()
                abort_token = _RATE_LIMIT_ABORT.set(eidos_abort)
                try:

                    async def _check_eidos(repo_item: DiscoveredRepo) -> tuple[DiscoveredRepo, bool] | None:
                        if eidos_abort.is_set():
                            return None
                        async with semaphore:
                            if eidos_abort.is_set():
                                return None
                            try:
                                exists = await client.has_eidos_dir(
                                    effective_source,
                                    repo_item,
                                    headers=headers,
                                    redact_secrets=tuple(seen_secrets),
                                    auth_headers_provider=discovery_auth_provider,
                                )
                            except ForgeRateLimitError:
                                eidos_abort.set()
                                raise
                            return repo_item, exists

                    check_outcomes = await asyncio.gather(
                        *(_check_eidos(r) for r in candidates),
                        return_exceptions=True,
                    )
                finally:
                    _RATE_LIMIT_ABORT.reset(abort_token)
                for repo_item, outcome in zip(candidates, check_outcomes, strict=True):
                    if isinstance(outcome, BaseException) and not isinstance(outcome, Exception):
                        raise outcome
                    if outcome is None:
                        continue
                    if isinstance(outcome, ForgeRateLimitError):
                        rate_limited = True
                        if outcome.retry_after_seconds is not None:
                            rate_limit_retry_after = max(rate_limit_retry_after or 0.0, outcome.retry_after_seconds)
                        check_errors.append(_redact_all(str(outcome), tuple(seen_secrets)))
                    elif isinstance(outcome, Exception):
                        check_errors.append(_redact_all(f"{repo_item.slug}: {outcome}", tuple(seen_secrets)))
                    else:
                        checked_repo, has_eidos = outcome
                        if has_eidos:
                            matched_repos.append(checked_repo)
            else:
                matched_repos = candidates

            if rate_limited:
                msg = truncate_error_message("; ".join(check_errors[:5]))
                finished_at = self._now()
                next_at = self._backoff_at(source, finished_at, retry_after=rate_limit_retry_after)
                await self.state_store.record_discovery_source_sync_result(
                    source.id,
                    synced_at=finished_at,
                    next_sync_at=next_at,
                    discovered_count=len(matched_repos),
                    registered_count=0,
                    disabled_count=0,
                    error=msg,
                    failed=True,
                    clear_sync_request_before=clear_before,
                )
                if self.metrics is not None:
                    self.metrics.discovery_sources_synced.inc(forge=source.forge, outcome="rate_limited")
                return DiscoverySyncResult(
                    source_id=source.id,
                    forge=source.forge,
                    org_or_group=source.org_or_group,
                    discovered=len(matched_repos),
                    skipped_invalid=skipped_invalid,
                    error=msg,
                    rate_limited=True,
                )

            matched_slugs = {r.slug for r in matched_repos}
            registered_or_owned_repos: list[DiscoveredRepo] = []
            seen_hook_slugs: set[str] = set()

            for repo_item in matched_repos:
                try:
                    upsert_res = await self.state_store.upsert_discovered_repo(
                        source_id=source.id,
                        forge=repo_item.forge,
                        slug=repo_item.slug,
                        default_branch=repo_item.default_branch,
                        clone_url=repo_item.clone_url,
                        token_env=None if source.credential_profile_id is not None else source.token_env,
                        credential_profile_id=source.credential_profile_id,
                        webhook_secret_env=source.webhook_secret_env,
                        default_index_enabled=source.default_index_enabled,
                    )
                    rec = upsert_res.repo
                    if (
                        upsert_res.outcome != "skipped_manual"
                        and rec.enabled
                        and rec.index_enabled
                        and repo_item.slug not in seen_hook_slugs
                    ):
                        seen_hook_slugs.add(repo_item.slug)
                        registered_or_owned_repos.append(repo_item)

                    if upsert_res.outcome == "registered":
                        registered += 1
                        if self.metrics is not None:
                            self.metrics.discovery_repos.inc(action="registered")
                        if rec.enabled and rec.index_enabled:
                            await self.state_store.enqueue_job(
                                rec.id,
                                branch=rec.default_branch,
                                trigger_source="poll",
                            )
                        await self.state_store.append_audit_event(
                            actor=actor,
                            action="repo.auto_registered",
                            target_type="repo",
                            target_id=str(rec.id),
                            details={
                                "discovery_source_id": source.id,
                                "forge": rec.forge,
                                "slug": rec.slug,
                                "default_branch": rec.default_branch,
                                "credential_profile_id": rec.credential_profile_id,
                            },
                        )
                    elif upsert_res.outcome == "enabled":
                        enabled_count += 1
                        if self.metrics is not None:
                            self.metrics.discovery_repos.inc(action="enabled")
                        if rec.enabled and rec.index_enabled:
                            await self.state_store.enqueue_job(
                                rec.id,
                                branch=rec.default_branch,
                                trigger_source="poll",
                            )
                        await self.state_store.append_audit_event(
                            actor=actor,
                            action="repo.auto_enabled",
                            target_type="repo",
                            target_id=str(rec.id),
                            details={
                                "discovery_source_id": source.id,
                                "forge": rec.forge,
                                "slug": rec.slug,
                            },
                        )
                    elif upsert_res.outcome == "updated":
                        updated += 1
                        if self.metrics is not None:
                            self.metrics.discovery_repos.inc(action="updated")
                        if upsert_res.default_branch_changed and rec.enabled and rec.index_enabled:
                            await self.state_store.enqueue_job(
                                rec.id,
                                branch=rec.default_branch,
                                trigger_source="poll",
                            )
                        await self.state_store.append_audit_event(
                            actor=actor,
                            action="repo.auto_updated",
                            target_type="repo",
                            target_id=str(rec.id),
                            details={
                                "discovery_source_id": source.id,
                                "forge": rec.forge,
                                "slug": rec.slug,
                                "default_branch": rec.default_branch,
                            },
                        )
                except (KeyError, NoResultFound) as exc:
                    _logger.warning(
                        "Skipping concurrently deleted repo '%s' during discovery source %d sync: %s",
                        repo_item.slug,
                        source.id,
                        exc,
                    )
                    continue

            # Safe auto-disable: run whenever full enumeration and all eidos/ checks succeeded cleanly.
            if not check_errors:
                archived_slugs = {r.slug.strip().strip("/").lower() for r in enumerated if r.archived}
                disabled_slugs = {
                    r.slug.strip().strip("/").lower()
                    for r in enumerated
                    if r.disabled or r.pending_delete or r.repository_disabled
                }
                existing_owned = await self.state_store.list_repos_for_discovery_source(source.id)
                for owned in existing_owned:
                    if not owned.enabled:
                        continue
                    if owned.slug in matched_slugs:
                        continue
                    if owned.slug in archived_slugs:
                        reason = "archived"
                    elif owned.slug in disabled_slugs:
                        reason = "disabled_or_pending_delete"
                    else:
                        reason = "deleted_or_filtered"
                    disabled_rec = await self.state_store.disable_discovered_repo(owned.id, source_id=source.id)
                    if disabled_rec is not None:
                        disabled += 1
                        if self.metrics is not None:
                            self.metrics.discovery_repos.inc(action="disabled")
                        await self.state_store.append_audit_event(
                            actor=actor,
                            action="repo.auto_disabled",
                            target_type="repo",
                            target_id=str(disabled_rec.id),
                            details={
                                "discovery_source_id": source.id,
                                "forge": disabled_rec.forge,
                                "slug": disabled_rec.slug,
                                "reason": reason,
                            },
                        )

            # Optional push webhook auto-provisioning / verification.
            webhooks_verified = 0
            webhooks_created = 0
            webhook_errors: list[str] = []
            webhook_rate_limited = False
            webhook_retry_after: float | None = None
            if source.auto_provision_webhook and registered_or_owned_repos:
                settings = await self.state_store.get_server_settings()
                public_api_url = (settings.public_api_url or "").strip().rstrip("/") if settings is not None else ""
                if not public_api_url:
                    webhook_errors.append(
                        "Webhook provisioning skipped: server_settings.public_api_url is not configured."
                    )
                else:
                    webhook_secret, secret_err = self._resolve_webhook_secret(source)
                    if secret_err or not webhook_secret:
                        webhook_errors.append(secret_err or "Webhook secret is not configured.")
                    else:
                        wh_headers, wh_redact, wh_auth_err = self._resolve_webhook_auth_headers(
                            source,
                            fallback_headers=headers,
                            fallback_redact_secrets=tuple(seen_secrets),
                        )
                        add_secrets(wh_redact)
                        wh_auth_provider = None if source.webhook_token_env else webhook_app_auth_provider
                        if (
                            wh_auth_err is None
                            and not source.webhook_token_env
                            and wh_auth_provider is not None
                            and not bool(getattr(client, "supports_auth_provider", False))
                        ):
                            resolved_wh = await wh_auth_provider()
                            wh_headers = dict(resolved_wh.headers)
                            add_secrets(resolved_wh.redact_secrets)
                        if wh_auth_err or wh_headers is None:
                            webhook_errors.append(
                                _redact_all(
                                    wh_auth_err or "Webhook token is not configured.",
                                    (*seen_secrets, webhook_secret),
                                )
                            )
                        else:
                            webhook_target = f"{public_api_url}/webhooks/{source.forge}"
                            hook_abort = asyncio.Event()
                            hook_abort_token = _RATE_LIMIT_ABORT.set(hook_abort)
                            try:

                                async def _ensure_hook(repo_item: DiscoveredRepo) -> str | None:
                                    if hook_abort.is_set():
                                        return None
                                    async with semaphore:
                                        if hook_abort.is_set():
                                            return None
                                        try:
                                            return await client.ensure_push_webhook(
                                                effective_source,
                                                repo_item,
                                                webhook_url=webhook_target,
                                                webhook_secret=webhook_secret,
                                                headers=wh_headers,
                                                redact_secrets=tuple(seen_secrets),
                                                auth_headers_provider=wh_auth_provider,
                                            )
                                        except ForgeRateLimitError:
                                            hook_abort.set()
                                            raise

                                hook_outcomes = await asyncio.gather(
                                    *(_ensure_hook(r) for r in registered_or_owned_repos),
                                    return_exceptions=True,
                                )
                            finally:
                                _RATE_LIMIT_ABORT.reset(hook_abort_token)
                            for repo_item, hook_out in zip(registered_or_owned_repos, hook_outcomes, strict=True):
                                if isinstance(hook_out, BaseException) and not isinstance(hook_out, Exception):
                                    raise hook_out
                                if hook_out is None:
                                    continue
                                if isinstance(hook_out, ForgeRateLimitError):
                                    webhook_rate_limited = True
                                    if hook_out.retry_after_seconds is not None:
                                        webhook_retry_after = max(
                                            webhook_retry_after or 0.0, hook_out.retry_after_seconds
                                        )
                                    webhook_errors.append(
                                        _redact_all(
                                            f"webhook {repo_item.slug}: {hook_out}",
                                            (*seen_secrets, webhook_secret),
                                        )
                                    )
                                elif isinstance(hook_out, Exception):
                                    webhook_errors.append(
                                        _redact_all(
                                            f"webhook {repo_item.slug}: {hook_out}",
                                            (*seen_secrets, webhook_secret),
                                        )
                                    )
                                elif hook_out == "verified":
                                    webhooks_verified += 1
                                else:
                                    webhooks_created += 1

            all_warnings = check_errors + webhook_errors
            final_error = truncate_error_message("; ".join(all_warnings[:5])) if all_warnings else None
            failed = bool(check_errors) or webhook_rate_limited
            finished_at = self._now()
            next_at = (
                self._backoff_at(source, finished_at, retry_after=webhook_retry_after)
                if failed
                else self._next_interval_at(source, finished_at)
            )
            await self.state_store.record_discovery_source_sync_result(
                source.id,
                synced_at=finished_at,
                next_sync_at=next_at,
                discovered_count=len(matched_repos),
                registered_count=registered,
                disabled_count=disabled,
                error=final_error,
                failed=failed,
                clear_sync_request_before=clear_before,
            )
            if self.metrics is not None:
                if webhook_rate_limited:
                    outcome = "rate_limited"
                elif check_errors:
                    outcome = "error"
                elif webhook_errors:
                    outcome = "webhook_error"
                else:
                    outcome = "ok"
                self.metrics.discovery_sources_synced.inc(forge=source.forge, outcome=outcome)
            return DiscoverySyncResult(
                source_id=source.id,
                forge=source.forge,
                org_or_group=source.org_or_group,
                discovered=len(matched_repos),
                registered=registered,
                updated=updated,
                enabled=enabled_count,
                disabled=disabled,
                webhooks_verified=webhooks_verified,
                webhooks_created=webhooks_created,
                skipped_invalid=skipped_invalid,
                error=final_error,
                rate_limited=webhook_rate_limited,
            )
        except Exception as exc:
            if _is_source_deleted_fk_error(exc):
                _logger.info(
                    "Discovery source %d (%s:%s) was deleted mid-sync; aborting cleanly.",
                    source.id,
                    source.forge,
                    source.org_or_group,
                )
                return DiscoverySyncResult(
                    source_id=source.id,
                    forge=source.forge,
                    org_or_group=source.org_or_group,
                    discovered=len(matched_repos),
                    registered=registered,
                    updated=updated,
                    enabled=enabled_count,
                    disabled=disabled,
                    skipped_invalid=skipped_invalid,
                    error="Discovery source deleted during sync",
                )
            msg = truncate_error_message(_redact_all(str(exc) or exc.__class__.__name__, tuple(seen_secrets)))
            _logger.warning(
                "Post-listing failure during discovery sync for source %d (%s:%s): %s",
                source.id,
                source.forge,
                source.org_or_group,
                msg,
            )
            finished_at = self._now()
            next_at = self._backoff_at(source, finished_at)
            try:
                await self.state_store.record_discovery_source_sync_result(
                    source.id,
                    synced_at=finished_at,
                    next_sync_at=next_at,
                    discovered_count=len(matched_repos),
                    registered_count=registered,
                    disabled_count=disabled,
                    error=msg,
                    failed=True,
                    clear_sync_request_before=clear_before,
                )
            except (SQLAlchemyError, Exception) as record_exc:
                _logger.warning(
                    "Failed to record discovery error backoff for source %d: %s",
                    source.id,
                    record_exc,
                )
            if self.metrics is not None:
                self.metrics.discovery_sources_synced.inc(forge=source.forge, outcome="error")
            return DiscoverySyncResult(
                source_id=source.id,
                forge=source.forge,
                org_or_group=source.org_or_group,
                discovered=len(matched_repos),
                registered=registered,
                updated=updated,
                enabled=enabled_count,
                disabled=disabled,
                skipped_invalid=skipped_invalid,
                error=msg,
            )

    async def discover_once(self) -> DiscoveryCycleResult:
        """Run one leader-elected discovery pass across all due or manually triggered discovery sources."""
        async with self.state_store.leader_lock(self.leader_lock_key) as acquired:
            if not acquired:
                if self.metrics is not None:
                    self.metrics.discovery_cycles.inc(leader="false")
                return DiscoveryCycleResult(acquired_lock=False)

            if self.metrics is not None:
                self.metrics.discovery_cycles.inc(leader="true")

            now = self._now()
            due_sources = await self.state_store.list_discovery_sources_due_for_sync(now=now, limit=self.batch_limit)
            if not due_sources:
                return DiscoveryCycleResult(acquired_lock=True)

            results: list[DiscoverySyncResult] = []
            for source in due_sources:
                try:
                    results.append(await self.sync_source(source))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    msg = truncate_error_message(_redact_all(str(exc) or exc.__class__.__name__, ()))
                    _logger.exception(
                        "Discovery sync failed unexpectedly for source %d (%s:%s); continuing remaining sources.",
                        source.id,
                        source.forge,
                        source.org_or_group,
                    )
                    if self.metrics is not None:
                        self.metrics.discovery_sources_synced.inc(forge=source.forge, outcome="error")
                    results.append(
                        DiscoverySyncResult(
                            source_id=source.id,
                            forge=source.forge,
                            org_or_group=source.org_or_group,
                            error=msg,
                        )
                    )
            return DiscoveryCycleResult(
                acquired_lock=True,
                sources_synced=len(results),
                results=tuple(results),
            )

    async def run_forever(
        self,
        stop_event: asyncio.Event,
        *,
        tick_seconds: float = DEFAULT_DISCOVERY_TICK_SECONDS,
    ) -> None:
        """Continuously run leader-elected discovery passes until stop_event is set."""
        interval = max(0.05, float(tick_seconds))
        while not stop_event.is_set():
            try:
                await self.discover_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.exception("Discovery loop cycle encountered an unexpected error.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=interval)


__all__ = [
    "DEFAULT_DISCOVERY_BASE_BACKOFF_SECONDS",
    "DEFAULT_DISCOVERY_BATCH_LIMIT",
    "DEFAULT_DISCOVERY_CONCURRENCY",
    "DEFAULT_DISCOVERY_HTTP_TIMEOUT_SECONDS",
    "DEFAULT_DISCOVERY_JITTER_FRACTION",
    "DEFAULT_DISCOVERY_MAX_BACKOFF_SECONDS",
    "DEFAULT_DISCOVERY_MAX_PAGES",
    "DEFAULT_DISCOVERY_TICK_SECONDS",
    "DEFAULT_GITHUB_WEBHOOK_SECRET_ENV",
    "DEFAULT_GITLAB_WEBHOOK_TOKEN_ENV",
    "GITHUB_DEFAULT_API_BASE",
    "GITLAB_DEFAULT_API_BASE",
    "DiscoveredRepo",
    "DiscoveryCycleResult",
    "DiscoveryRunner",
    "DiscoverySyncResult",
    "ForgeAuthHeaderProvider",
    "ForgeDiscoveryClient",
    "ForgeDiscoveryError",
    "ForgeRateLimitError",
    "GitHubDiscoveryClient",
    "GitLabDiscoveryClient",
    "RequestAuthProvider",
    "ResolvedRequestAuth",
]
