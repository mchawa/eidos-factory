"""Stateless FastAPI ASGI application, runtime wiring, serializers, probes, and Prometheus metrics for api-index."""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import orjson
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from api_index.api.schemas import HealthResponse, ReadyResponse, format_validation_error
from api_index.config.settings import (
    DEFAULT_MAX_BODY_BYTES,
    DEFAULT_MAX_BULK_BODY_BYTES,
    DEFAULT_MAX_BULK_REPOS,
    DEFAULT_MAX_WEBHOOK_BYTES,
    DEFAULT_PORTAL_TICKET_TTL_SECONDS,
    DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS,
    DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS,
    load_api_index_settings_from_env,
)
from api_index.repositories import ApiIndexRepository, PostgresApiIndexRepository
from api_index.services.auth import AuthenticatedPrincipal, AuthError, TokenAuthenticator, TokenRateLimiter
from api_index.services.embed_proxy import EmbedProxyClient
from api_index.services.portal import PortalTicketSigner, install_portal_access_log_filter
from api_index.services.webhooks import WebhookDeliveryCache
from factory_core.db.engine import create_async_db_engine
from factory_core.db.types import (
    ApiTokenRecord,
    AuditEventRecord,
    DiscoverySourceRecord,
    ForgeCredentialRecord,
    IndexJobRecord,
    RepoRecord,
    ServerSettingsRecord,
    SnapshotRecord,
)
from factory_core.observability import (
    CONTENT_TYPE_PROMETHEUS,
    Counter,
    Histogram,
    MetricsRegistry,
    configure_json_logging,
)
from factory_core.storage import S3SnapshotStore, SnapshotStore, create_snapshot_store_from_env
from factory_core.version import __version__

SERVICE_NAME = "eidos-factory-api-index"

_ALLOWED_METRIC_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_POSITIVE_INT_RE = re.compile(r"\A[1-9][0-9]{0,17}\Z")
_NON_NEGATIVE_INT_RE = re.compile(r"\A(?:0|[1-9][0-9]{0,17})\Z")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


class OrjsonResponse(JSONResponse):
    """FastAPI JSONResponse subclass serializing payloads directly via orjson (zero stdlib json)."""

    def render(self, content: Any) -> bytes:
        return orjson.dumps(content)


def orjson_response(
    payload: Any,
    *,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
) -> OrjsonResponse:
    """Serialize payload with FastAPI OrjsonResponse."""
    return OrjsonResponse(
        content=payload,
        status_code=status_code,
        headers=dict(headers) if headers else None,
    )


def error_response(
    message: str,
    *,
    status_code: int,
    headers: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> OrjsonResponse:
    """Build a uniform JSON error response using OrjsonResponse."""
    body: dict[str, Any] = {"error": message}
    if extra:
        body.update(extra)
    return orjson_response(body, status_code=status_code, headers=headers)


async def read_bounded_bytes(request: Request, *, max_bytes: int) -> bytes | Response:
    """Read an HTTP request body strictly bounded to max_bytes, returning 413 if exceeded."""
    raw_len = request.headers.get("content-length", "").strip()
    if raw_len:
        try:
            declared = int(raw_len)
        except ValueError:
            return error_response("Invalid Content-Length header.", status_code=400)
        if declared < 0:
            return error_response("Invalid Content-Length header.", status_code=400)
        if declared > max_bytes:
            return error_response(f"Request body exceeds maximum size ({max_bytes} bytes).", status_code=413)

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return error_response(f"Request body exceeds maximum size ({max_bytes} bytes).", status_code=413)
        chunks.append(chunk)
    return b"".join(chunks)


async def read_bounded_json(
    request: Request,
    *,
    max_bytes: int = DEFAULT_MAX_BODY_BYTES,
    allow_empty: bool = False,
) -> dict[str, Any] | Response:
    """Read and decode a bounded JSON object body using orjson."""
    raw = await read_bounded_bytes(request, max_bytes=max_bytes)
    if isinstance(raw, Response):
        return raw
    if not raw.strip():
        if allow_empty:
            return {}
        return error_response("Request body must be a JSON object.", status_code=400)
    try:
        parsed = orjson.loads(raw)
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        return error_response("Request body must be valid JSON.", status_code=400)
    if not isinstance(parsed, dict):
        return error_response("Request body must be a JSON object.", status_code=400)
    return parsed


def parse_positive_int(
    raw: str,
    *,
    label: str,
    headers: Mapping[str, str] | None = None,
) -> int | Response:
    """Parse a positive base-10 integer string (path or query param), returning 400 on error."""
    cleaned = raw.strip()
    if not _POSITIVE_INT_RE.fullmatch(cleaned):
        return error_response(f"Invalid '{label}'; expected a positive integer.", status_code=400, headers=headers)
    return int(cleaned)


def parse_pagination_params(
    request: Request,
    *,
    default_limit: int = 50,
    max_limit: int = 500,
) -> tuple[int, int] | Response:
    """Parse optional limit and offset query parameters within strict bounds."""
    raw_limit = request.query_params.get("limit")
    raw_offset = request.query_params.get("offset")
    limit = default_limit
    offset = 0
    if raw_limit is not None and raw_limit.strip():
        if not _POSITIVE_INT_RE.fullmatch(raw_limit.strip()):
            return error_response(f"'limit' must be an integer between 1 and {max_limit}.", status_code=400)
        limit = int(raw_limit.strip())
        if limit > max_limit:
            return error_response(f"'limit' must be an integer between 1 and {max_limit}.", status_code=400)
    if raw_offset is not None and raw_offset.strip():
        if not _NON_NEGATIVE_INT_RE.fullmatch(raw_offset.strip()):
            return error_response("'offset' must be a non-negative integer.", status_code=400)
        offset = int(raw_offset.strip())
    return limit, offset


def sanitize_actor_header(raw_header: str | None, *, fallback: str) -> str:
    """Sanitize optional X-Eidos-Actor header for audit logging, falling back to principal actor."""
    if not raw_header:
        return fallback
    cleaned = _CONTROL_CHARS_RE.sub("", raw_header).strip()
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return fallback
    return cleaned[:120]


def format_iso(dt: datetime | None) -> str | None:
    """Format a datetime as UTC ISO-8601 string or None."""
    if dt is None:
        return None
    utc = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return utc.isoformat()


def default_server_settings() -> ServerSettingsRecord:
    """Return canonical fallback ServerSettingsRecord defaults if singleton row is not yet seeded."""
    return ServerSettingsRecord(
        id=1,
        enable_embeddings=True,
        default_history_depth=500,
        default_max_snapshots=5,
        default_poll_interval_seconds=300,
        public_api_url=None,
        default_rate_limit_rpm=120,
        presigned_redirect_enabled=False,
        presigned_ttl_seconds=300,
        portal_enabled=False,
        updated_at=datetime.now(UTC),
    )


async def get_effective_settings(store: ApiIndexRepository) -> ServerSettingsRecord:
    """Fetch singleton server_settings or return safe canonical defaults."""
    settings = await store.get_server_settings()
    return settings if settings is not None else default_server_settings()


def serialize_settings(settings: ServerSettingsRecord) -> dict[str, Any]:
    """Serialize ServerSettingsRecord matching web-console ServerSettingsRecord."""
    return {
        "enable_embeddings": settings.enable_embeddings,
        "default_history_depth": settings.default_history_depth,
        "default_max_snapshots": settings.default_max_snapshots,
        "default_poll_interval_seconds": settings.default_poll_interval_seconds,
        "public_api_url": settings.public_api_url,
        "default_rate_limit_rpm": settings.default_rate_limit_rpm,
        "presigned_redirect_enabled": settings.presigned_redirect_enabled,
        "presigned_ttl_seconds": settings.presigned_ttl_seconds,
        "portal_enabled": settings.portal_enabled,
        "updated_at": format_iso(settings.updated_at),
    }


def _snapshot_has_portal(snapshot: SnapshotRecord) -> bool:
    return bool(snapshot.portal_prefix and snapshot.portal_prefix.strip())


def serialize_snapshot(snapshot: SnapshotRecord) -> dict[str, Any]:
    """Serialize SnapshotRecord for client and admin API responses."""
    return {
        "id": snapshot.id,
        "repo_id": snapshot.repo_id,
        "commit_sha": snapshot.commit_sha,
        "branch": snapshot.branch,
        "schema_version": snapshot.schema_version,
        "embedding_schema_version": snapshot.embedding_schema_version,
        "uncompressed_sha256": snapshot.uncompressed_sha256,
        "uncompressed_bytes": snapshot.uncompressed_bytes,
        "zstd_object_key": snapshot.zstd_object_key,
        "zstd_sha256": snapshot.zstd_sha256,
        "zstd_bytes": snapshot.zstd_bytes,
        "gzip_object_key": snapshot.gzip_object_key,
        "gzip_sha256": snapshot.gzip_sha256,
        "gzip_bytes": snapshot.gzip_bytes,
        "has_embeddings": snapshot.has_embeddings,
        "embedding_warning": snapshot.embedding_warning,
        "has_portal": _snapshot_has_portal(snapshot),
        "portal_prefix": snapshot.portal_prefix,
        "portal_built_at": format_iso(snapshot.portal_built_at),
        "portal_warning": snapshot.portal_warning,
        "is_latest": snapshot.is_latest,
        "built_at": format_iso(snapshot.built_at),
        "build_duration_ms": snapshot.build_duration_ms,
    }


def serialize_snapshot_history_item(snapshot: SnapshotRecord) -> dict[str, Any]:
    """Serialize a lightweight SnapshotRecord history entry omitting internal storage keys and portal_prefix."""
    return {
        "id": snapshot.id,
        "branch": snapshot.branch,
        "commit_sha": snapshot.commit_sha,
        "is_latest": snapshot.is_latest,
        "schema_version": snapshot.schema_version,
        "embedding_schema_version": snapshot.embedding_schema_version,
        "has_embeddings": snapshot.has_embeddings,
        "built_at": format_iso(snapshot.built_at),
        "has_portal": _snapshot_has_portal(snapshot),
        "portal_built_at": format_iso(snapshot.portal_built_at),
        "portal_warning": snapshot.portal_warning,
    }


def serialize_job(job: IndexJobRecord, *, repo_slug: str | None = None) -> dict[str, Any]:
    """Serialize IndexJobRecord matching web-console IndexJobRecord."""
    payload: dict[str, Any] = {
        "id": job.id,
        "repo_id": job.repo_id,
        "requested_sha": job.requested_sha,
        "branch": job.branch,
        "trigger_source": job.trigger_source,
        "status": job.status,
        "priority": job.priority,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "run_after": format_iso(job.run_after),
        "worker_id": job.worker_id,
        "lease_expires_at": format_iso(job.lease_expires_at),
        "started_at": format_iso(job.started_at),
        "finished_at": format_iso(job.finished_at),
        "snapshot_id": job.snapshot_id,
        "error_message": job.error_message,
        "created_at": format_iso(job.created_at),
        "updated_at": format_iso(job.updated_at),
    }
    if repo_slug is not None:
        payload["repo_slug"] = repo_slug
    return payload


def _sort_branch_snapshots(
    branch_snapshots: Sequence[SnapshotRecord],
    *,
    default_branch: str,
) -> list[SnapshotRecord]:
    return sorted(branch_snapshots, key=lambda snap: (snap.branch != default_branch, snap.branch))


def serialize_forge_credential(
    credential: ForgeCredentialRecord,
    *,
    repos_count: int = 0,
    discovery_sources_count: int = 0,
) -> dict[str, Any]:
    """Serialize ForgeCredentialRecord for /v1/admin/credentials (refs only; zero raw tokens or PEMs)."""
    return {
        "id": credential.id,
        "name": credential.name,
        "forge": credential.forge,
        "auth_kind": credential.auth_kind,
        "api_base_url": credential.api_base_url,
        "token_env": credential.token_env,
        "github_app_id": credential.github_app_id,
        "github_app_installation_id": credential.github_app_installation_id,
        "github_app_private_key_env": credential.github_app_private_key_env,
        "github_app_private_key_file": credential.github_app_private_key_file,
        "repos_count": repos_count,
        "discovery_sources_count": discovery_sources_count,
        "created_at": format_iso(credential.created_at),
        "updated_at": format_iso(credential.updated_at),
    }


def serialize_admin_repo(
    repo: RepoRecord,
    *,
    credential_profile: ForgeCredentialRecord | None = None,
    latest_snapshot: SnapshotRecord | None = None,
    branch_snapshots: Sequence[SnapshotRecord] | None = None,
    snapshot_count: int | None = None,
    active_job: IndexJobRecord | None = None,
    active_jobs: Sequence[IndexJobRecord] | None = None,
) -> dict[str, Any]:
    """Serialize RepoRecord for /v1/admin/repos endpoints (env-var refs only; zero raw secrets)."""
    resolved_active_jobs = (
        list(active_jobs) if active_jobs is not None else ([active_job] if active_job is not None else [])
    )
    resolved_active_job = (
        active_job if active_job is not None else (resolved_active_jobs[0] if resolved_active_jobs else None)
    )
    if repo.credential_profile_id is not None:
        auth_mode = "profile"
    elif repo.github_app_id is not None:
        auth_mode = "github_app"
    elif repo.token_env:
        auth_mode = "pat"
    else:
        auth_mode = "none"
    payload: dict[str, Any] = {
        "id": repo.id,
        "forge": repo.forge,
        "slug": repo.slug,
        "default_branch": repo.default_branch,
        "tracked_branches": list(repo.tracked_branches),
        "clone_url": repo.clone_url,
        "auth_mode": auth_mode,
        "credential_profile_id": repo.credential_profile_id,
        "credential_profile_name": credential_profile.name if credential_profile is not None else None,
        "credential_profile_auth_kind": credential_profile.auth_kind if credential_profile is not None else None,
        "token_env": repo.token_env,
        "webhook_secret_env": repo.webhook_secret_env,
        "github_app_id": repo.github_app_id,
        "github_app_installation_id": repo.github_app_installation_id,
        "github_app_private_key_env": repo.github_app_private_key_env,
        "github_app_private_key_file": repo.github_app_private_key_file,
        "enabled": repo.enabled,
        "index_enabled": repo.index_enabled,
        "portal_enabled": repo.portal_enabled,
        "history_depth": repo.history_depth,
        "max_snapshots": repo.max_snapshots,
        "poll_interval_seconds": repo.poll_interval_seconds,
        "discovery_source_id": repo.discovery_source_id,
        "last_polled_at": format_iso(repo.last_polled_at),
        "last_remote_sha": repo.last_remote_sha,
        "poll_failure_count": repo.poll_failure_count,
        "next_poll_at": format_iso(repo.next_poll_at),
        "created_at": format_iso(repo.created_at),
        "updated_at": format_iso(repo.updated_at),
    }
    if (
        latest_snapshot is not None
        or snapshot_count is not None
        or resolved_active_job is not None
        or active_jobs is not None
    ):
        payload["latest_snapshot"] = serialize_snapshot(latest_snapshot) if latest_snapshot is not None else None
    if branch_snapshots is not None:
        payload["branch_snapshots"] = [
            serialize_snapshot(snap)
            for snap in _sort_branch_snapshots(branch_snapshots, default_branch=repo.default_branch)
        ]
    elif latest_snapshot is not None:
        payload["branch_snapshots"] = [serialize_snapshot(latest_snapshot)]
    elif snapshot_count is not None:
        payload["branch_snapshots"] = []
    if snapshot_count is not None:
        payload["snapshot_count"] = snapshot_count
    if resolved_active_job is not None or active_jobs is not None or snapshot_count is not None:
        payload["active_job"] = (
            serialize_job(resolved_active_job, repo_slug=repo.slug) if resolved_active_job is not None else None
        )
        payload["active_jobs"] = [serialize_job(job, repo_slug=repo.slug) for job in resolved_active_jobs]
    return payload


def serialize_discovery_source(
    source: DiscoverySourceRecord,
    *,
    credential_profile: ForgeCredentialRecord | None = None,
) -> dict[str, Any]:
    """Serialize DiscoverySourceRecord for /v1/admin/discovery-sources (env-var refs only; zero raw secrets)."""
    if source.credential_profile_id is not None:
        auth_mode = "profile"
    elif source.token_env:
        auth_mode = "pat"
    else:
        auth_mode = "none"
    return {
        "id": source.id,
        "forge": source.forge,
        "org_or_group": source.org_or_group,
        "api_base_url": source.api_base_url,
        "auth_mode": auth_mode,
        "credential_profile_id": source.credential_profile_id,
        "credential_profile_name": credential_profile.name if credential_profile is not None else None,
        "credential_profile_auth_kind": credential_profile.auth_kind if credential_profile is not None else None,
        "token_env": source.token_env,
        "webhook_token_env": source.webhook_token_env,
        "webhook_secret_env": source.webhook_secret_env,
        "require_eidos_dir": source.require_eidos_dir,
        "topic_filter": list(source.topic_filter),
        "include_regex": source.include_regex,
        "exclude_regex": source.exclude_regex,
        "default_index_enabled": source.default_index_enabled,
        "auto_provision_webhook": source.auto_provision_webhook,
        "sync_interval_seconds": source.sync_interval_seconds,
        "enabled": source.enabled,
        "last_synced_at": format_iso(source.last_synced_at),
        "last_error": source.last_error,
        "last_discovered_count": source.last_discovered_count,
        "last_registered_count": source.last_registered_count,
        "last_disabled_count": source.last_disabled_count,
        "sync_requested_at": format_iso(source.sync_requested_at),
        "next_sync_at": format_iso(source.next_sync_at),
        "sync_failure_count": source.sync_failure_count,
        "created_at": format_iso(source.created_at),
        "updated_at": format_iso(source.updated_at),
    }


def serialize_retained_snapshot(snapshot: SnapshotRecord) -> dict[str, Any]:
    """Serialize compact SnapshotRecord summary for closest merge-base client resolution."""
    return {
        "commit_sha": snapshot.commit_sha,
        "schema_version": snapshot.schema_version,
        "embedding_schema_version": snapshot.embedding_schema_version,
        "has_embeddings": snapshot.has_embeddings,
        "built_at": format_iso(snapshot.built_at),
    }


def serialize_client_repo(
    repo: RepoRecord,
    *,
    latest_snapshot: SnapshotRecord | None,
    branch_snapshots: Sequence[SnapshotRecord] | None = None,
    available_snapshots: Sequence[SnapshotRecord] | None = None,
) -> dict[str, Any]:
    """Serialize RepoRecord summary for client GET /v1/repos (omits internal env-var references)."""
    resolved_branch_snaps = (
        _sort_branch_snapshots(branch_snapshots, default_branch=repo.default_branch)
        if branch_snapshots is not None
        else ([latest_snapshot] if latest_snapshot is not None else [])
    )
    payload: dict[str, Any] = {
        "id": repo.id,
        "repo_id": repo.id,
        "forge": repo.forge,
        "slug": repo.slug,
        "default_branch": repo.default_branch,
        "tracked_branches": list(repo.tracked_branches),
        "enabled": repo.enabled,
        "index_enabled": repo.index_enabled,
        "latest_snapshot": serialize_snapshot(latest_snapshot) if latest_snapshot is not None else None,
        "branch_snapshots": [serialize_snapshot(snap) for snap in resolved_branch_snaps],
    }
    if available_snapshots is not None:
        payload["available_snapshots"] = [serialize_retained_snapshot(snap) for snap in available_snapshots]
    return payload


def serialize_token(token: ApiTokenRecord) -> dict[str, Any]:
    """Serialize ApiTokenRecord for /v1/admin/tokens (NEVER includes token_hash or plaintext)."""
    return {
        "id": token.id,
        "name": token.name,
        "token_prefix": token.token_prefix,
        "role": token.role,
        "scope_mode": token.scope_mode,
        "repo_ids": list(token.repo_ids),
        "rate_limit_rpm": token.rate_limit_rpm,
        "expires_at": format_iso(token.expires_at),
        "revoked_at": format_iso(token.revoked_at),
        "last_used_at": format_iso(token.last_used_at),
        "created_by": token.created_by,
        "created_at": format_iso(token.created_at),
    }


def serialize_audit_event(event: AuditEventRecord) -> dict[str, Any]:
    """Serialize AuditEventRecord for /v1/admin/audit."""
    return {
        "id": event.id,
        "actor": event.actor,
        "action": event.action,
        "target_type": event.target_type,
        "target_id": event.target_id,
        "details": event.details,
        "created_at": format_iso(event.created_at),
    }


@dataclass(slots=True)
class ApiIndexMetrics:
    """Prometheus metric instruments registered on the api-index MetricsRegistry."""

    http_requests: Counter
    http_duration: Histogram
    snapshot_downloads: Counter
    embed_requests: Counter
    webhooks: Counter


def create_api_index_metrics(registry: MetricsRegistry) -> ApiIndexMetrics:
    """Register canonical Prometheus counters and histograms for api-index."""
    return ApiIndexMetrics(
        http_requests=registry.counter(
            "eidos_api_http_requests_total",
            "Total HTTP requests handled by api-index.",
            labels=("method", "route", "status"),
        ),
        http_duration=registry.histogram(
            "eidos_api_http_request_duration_seconds",
            "HTTP request latency in seconds for api-index.",
            labels=("method", "route"),
        ),
        snapshot_downloads=registry.counter(
            "eidos_api_snapshot_downloads_total",
            "Total index snapshot download attempts by encoding and outcome.",
            labels=("encoding", "outcome"),
        ),
        embed_requests=registry.counter(
            "eidos_api_embed_requests_total",
            "Total POST /v1/embed requests by outcome.",
            labels=("outcome",),
        ),
        webhooks=registry.counter(
            "eidos_api_webhooks_total",
            "Total incoming GitHub/GitLab push webhook requests by outcome.",
            labels=("forge", "outcome"),
        ),
    )


@dataclass
class ApiIndexRuntime:
    """Shared stateless dependencies injected into all api-index routes."""

    store: ApiIndexRepository
    snapshot_store: SnapshotStore
    authenticator: TokenAuthenticator
    rate_limiter: TokenRateLimiter
    embed_proxy: EmbedProxyClient
    metrics_registry: MetricsRegistry
    metrics: ApiIndexMetrics
    allowed_secret_envs: frozenset[str] | None = None
    allowed_secret_file_dirs: tuple[str, ...] | None = None
    host_env: Mapping[str, str] | None = None
    allow_private_clone_hosts: bool = False
    allow_loopback_clone_hosts: bool = False
    trust_proxy_headers: bool = False
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    max_webhook_bytes: int = DEFAULT_MAX_WEBHOOK_BYTES
    max_bulk_body_bytes: int = DEFAULT_MAX_BULK_BODY_BYTES
    max_bulk_repos: int = DEFAULT_MAX_BULK_REPOS
    readyz_probe_timeout_seconds: float = DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS
    readyz_embed_timeout_seconds: float = DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS
    portal_signer: PortalTicketSigner | None = None
    portal_ticket_ttl_seconds: int = DEFAULT_PORTAL_TICKET_TTL_SECONDS
    webhook_dedup_cache: WebhookDeliveryCache | None = None
    _engine: AsyncEngine | None = None
    _owns_snapshot_store: bool = False
    _owns_embed_proxy: bool = False

    def get_portal_signer(self) -> PortalTicketSigner:
        if self.portal_signer is None:
            self.portal_signer = PortalTicketSigner(default_ttl_seconds=self.portal_ticket_ttl_seconds)
        return self.portal_signer

    def get_webhook_dedup_cache(self) -> WebhookDeliveryCache:
        if self.webhook_dedup_cache is None:
            self.webhook_dedup_cache = WebhookDeliveryCache()
        return self.webhook_dedup_cache

    async def aclose(self) -> None:
        """Release owned HTTP pools and database engines on ASGI shutdown."""
        if self._owns_embed_proxy:
            await self.embed_proxy.aclose()
        if self._owns_snapshot_store:
            await self.snapshot_store.aclose()
        if self._engine is not None:
            await self._engine.dispose()


async def authenticate_request(
    request: Request,
    runtime: ApiIndexRuntime,
    *,
    require_admin: bool = False,
) -> AuthenticatedPrincipal | Response:
    """Authenticate Bearer header against bootstrap ADMIN_API_TOKEN and DB api_tokens."""
    try:
        principal = await runtime.authenticator.authenticate_bearer(request.headers.get("authorization"))
        if require_admin:
            principal.require_admin()
        return principal
    except AuthError as exc:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return error_response(exc.message, status_code=exc.status_code, headers=headers)


async def enforce_token_rate_limit(
    principal: AuthenticatedPrincipal,
    runtime: ApiIndexRuntime,
    *,
    settings: ServerSettingsRecord | None = None,
) -> Response | None:
    """Enforce per-token RPM rate limits, returning 429 + Retry-After when exceeded."""
    resolved_settings = settings if settings is not None else await get_effective_settings(runtime.store)
    limit_rpm = (
        principal.rate_limit_rpm if principal.rate_limit_rpm is not None else resolved_settings.default_rate_limit_rpm
    )
    decision = runtime.rate_limiter.check(principal.rate_limit_key, limit_rpm=max(1, limit_rpm))
    if decision.allowed:
        return None
    retry_after = max(1, math.ceil(decision.retry_after_seconds))
    return error_response(
        "Rate limit exceeded for API token.",
        status_code=429,
        headers={
            "Retry-After": str(retry_after),
            "X-RateLimit-Limit": str(decision.limit_rpm),
            "X-RateLimit-Remaining": "0",
        },
        extra={"retry_after_seconds": retry_after},
    )


def build_api_index_runtime_from_env(env: Mapping[str, str] | None = None) -> ApiIndexRuntime:
    """Construct a production ApiIndexRuntime from canonical environment variables."""
    source = os.environ if env is None else env
    settings = load_api_index_settings_from_env(source)

    engine = create_async_db_engine(settings.database_url)
    store: ApiIndexRepository = PostgresApiIndexRepository(engine)
    snapshot_store = create_snapshot_store_from_env(source)
    authenticator = TokenAuthenticator(
        store,
        bootstrap_admin_token=settings.admin_api_token,
        host_env=source,
    )
    rate_limiter = TokenRateLimiter()
    embed_proxy = EmbedProxyClient(
        base_url=settings.embed_service_url,
        internal_token=settings.embed_internal_token,
        timeout_seconds=settings.embed_proxy_timeout_seconds,
        health_timeout_seconds=settings.embed_health_timeout_seconds,
    )
    portal_signer = PortalTicketSigner(
        signing_secret=settings.portal_signing_secret,
        fallback_secret=settings.admin_api_token,
        default_ttl_seconds=settings.portal_ticket_ttl_seconds,
    )
    registry = MetricsRegistry()
    metrics = create_api_index_metrics(registry)

    return ApiIndexRuntime(
        store=store,
        snapshot_store=snapshot_store,
        authenticator=authenticator,
        rate_limiter=rate_limiter,
        embed_proxy=embed_proxy,
        metrics_registry=registry,
        metrics=metrics,
        allowed_secret_envs=settings.allowed_secret_envs,
        allowed_secret_file_dirs=settings.allowed_secret_file_dirs,
        host_env=source,
        allow_private_clone_hosts=settings.allow_private_clone_hosts,
        allow_loopback_clone_hosts=settings.allow_loopback_clone_hosts,
        trust_proxy_headers=settings.trust_proxy_headers,
        max_body_bytes=settings.max_body_bytes,
        max_webhook_bytes=settings.max_webhook_bytes,
        max_bulk_body_bytes=settings.max_bulk_body_bytes,
        max_bulk_repos=settings.max_bulk_repos,
        readyz_probe_timeout_seconds=settings.readyz_probe_timeout_seconds,
        readyz_embed_timeout_seconds=settings.readyz_embed_timeout_seconds,
        portal_signer=portal_signer,
        portal_ticket_ttl_seconds=settings.portal_ticket_ttl_seconds,
        webhook_dedup_cache=WebhookDeliveryCache(),
        _engine=engine,
        _owns_snapshot_store=True,
        _owns_embed_proxy=True,
    )


def build_api_index_app(
    runtime: ApiIndexRuntime | None = None,
    *,
    store: ApiIndexRepository | None = None,
    snapshot_store: SnapshotStore | None = None,
    authenticator: TokenAuthenticator | None = None,
    rate_limiter: TokenRateLimiter | None = None,
    embed_proxy: EmbedProxyClient | None = None,
    metrics_registry: MetricsRegistry | None = None,
    allowed_secret_envs: frozenset[str] | None = None,
    allowed_secret_file_dirs: tuple[str, ...] | None = None,
    host_env: Mapping[str, str] | None = None,
    bootstrap_admin_token: str | None = None,
    portal_signing_secret: str | None = None,
    portal_ticket_ttl_seconds: int = DEFAULT_PORTAL_TICKET_TTL_SECONDS,
    allow_private_clone_hosts: bool = False,
    allow_loopback_clone_hosts: bool = False,
    trust_proxy_headers: bool = False,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    max_webhook_bytes: int = DEFAULT_MAX_WEBHOOK_BYTES,
    max_bulk_body_bytes: int = DEFAULT_MAX_BULK_BODY_BYTES,
    max_bulk_repos: int = DEFAULT_MAX_BULK_REPOS,
    readyz_probe_timeout_seconds: float = DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS,
    readyz_embed_timeout_seconds: float = DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS,
    webhook_dedup_cache: WebhookDeliveryCache | None = None,
) -> FastAPI:
    """Create the stateless FastAPI ASGI app exposing CTR-API-INDEX (:8081)."""
    if runtime is None:
        if store is None or snapshot_store is None:
            raise ValueError("build_api_index_app requires either 'runtime' or both 'store' and 'snapshot_store'.")
        resolved_registry = metrics_registry or MetricsRegistry()
        resolved_auth = authenticator or TokenAuthenticator(
            store,
            bootstrap_admin_token=bootstrap_admin_token,
            host_env=host_env,
        )
        resolved_limiter = rate_limiter or TokenRateLimiter()
        resolved_embed = embed_proxy or EmbedProxyClient.from_env(host_env)
        resolved_signer = PortalTicketSigner(
            signing_secret=portal_signing_secret,
            fallback_secret=bootstrap_admin_token,
            default_ttl_seconds=portal_ticket_ttl_seconds,
        )
        runtime = ApiIndexRuntime(
            store=store,
            snapshot_store=snapshot_store,
            authenticator=resolved_auth,
            rate_limiter=resolved_limiter,
            embed_proxy=resolved_embed,
            metrics_registry=resolved_registry,
            metrics=create_api_index_metrics(resolved_registry),
            allowed_secret_envs=allowed_secret_envs,
            allowed_secret_file_dirs=allowed_secret_file_dirs,
            host_env=host_env,
            allow_private_clone_hosts=allow_private_clone_hosts,
            allow_loopback_clone_hosts=allow_loopback_clone_hosts,
            trust_proxy_headers=trust_proxy_headers,
            max_body_bytes=max_body_bytes,
            max_webhook_bytes=max_webhook_bytes,
            max_bulk_body_bytes=max_bulk_body_bytes,
            max_bulk_repos=max_bulk_repos,
            readyz_probe_timeout_seconds=readyz_probe_timeout_seconds,
            readyz_embed_timeout_seconds=readyz_embed_timeout_seconds,
            portal_signer=resolved_signer,
            portal_ticket_ttl_seconds=portal_ticket_ttl_seconds,
            webhook_dedup_cache=webhook_dedup_cache or WebhookDeliveryCache(),
            _owns_embed_proxy=embed_proxy is None,
        )

    from api_index.api.routes_admin import build_admin_router
    from api_index.api.routes_client import build_client_router
    from api_index.api.routes_webhooks import build_webhook_router

    @contextlib.asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        try:
            yield
        finally:
            await runtime.aclose()

    app = FastAPI(
        title="Eidos Factory API Index Service",
        version=__version__,
        default_response_class=OrjsonResponse,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=_lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(_request: Request, exc: RequestValidationError) -> OrjsonResponse:
        return error_response(format_validation_error(exc), status_code=400)

    @app.middleware("http")
    async def _metrics_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        start = time.monotonic()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            elapsed = max(0.0, time.monotonic() - start)
            route = request.scope.get("route")
            route_path = getattr(route, "path", None)
            label_route = route_path if isinstance(route_path, str) else "unmatched"
            raw_method = request.method.upper()
            label_method = raw_method if raw_method in _ALLOWED_METRIC_METHODS else "OTHER"
            runtime.metrics.http_requests.inc(method=label_method, route=label_route, status=str(status_code))
            runtime.metrics.http_duration.observe(elapsed, method=label_method, route=label_route)

    @app.get("/healthz")
    async def healthz() -> OrjsonResponse:
        payload = HealthResponse(status="ok", service=SERVICE_NAME, version=__version__)
        return orjson_response(payload.model_dump())

    @app.get("/readyz")
    async def readyz() -> OrjsonResponse:
        probe_timeout = max(0.05, runtime.readyz_probe_timeout_seconds)
        embed_timeout = max(0.05, runtime.readyz_embed_timeout_seconds)

        async def _check_db() -> bool:
            try:
                return bool(await asyncio.wait_for(runtime.store.check_health(), timeout=probe_timeout))
            except Exception:
                return False

        async def _check_storage() -> bool:
            try:
                if isinstance(runtime.snapshot_store, S3SnapshotStore):
                    coro = runtime.snapshot_store.check_health(timeout_seconds=probe_timeout)
                else:
                    coro = runtime.snapshot_store.check_health()
                return bool(await asyncio.wait_for(coro, timeout=probe_timeout))
            except Exception:
                return False

        async def _check_embed() -> bool:
            if not runtime.embed_proxy.is_configured:
                return False
            try:
                embed_status = await asyncio.wait_for(
                    runtime.embed_proxy.check_health(
                        embeddings_enabled_setting=True,
                        timeout_seconds=embed_timeout,
                    ),
                    timeout=embed_timeout,
                )
                return embed_status.healthy
            except Exception:
                return False

        db_ok, storage_ok, embed_ok = await asyncio.gather(
            _check_db(),
            _check_storage(),
            _check_embed(),
        )

        ready = db_ok and storage_ok
        payload = ReadyResponse(
            status="ready" if ready else "not_ready",
            service=SERVICE_NAME,
            db_ok=db_ok,
            storage_ok=storage_ok,
            embed_ok=embed_ok,
        )
        return orjson_response(payload.model_dump(), status_code=200 if ready else 503)

    @app.get("/metrics")
    async def metrics_endpoint() -> PlainTextResponse:
        body = runtime.metrics_registry.render_prometheus()
        return PlainTextResponse(content=body, status_code=200, media_type=CONTENT_TYPE_PROMETHEUS)

    install_portal_access_log_filter()
    app.include_router(build_client_router(runtime))
    app.include_router(build_webhook_router(runtime))
    app.include_router(build_admin_router(runtime))
    app.state.runtime = runtime
    return app


def serve_api_index(*, host: str = "127.0.0.1", port: int = 8081) -> None:
    """Configure JSON logging, build the api-index FastAPI app from env, and launch uvicorn."""
    configure_json_logging(SERVICE_NAME)
    install_portal_access_log_filter()
    runtime = build_api_index_runtime_from_env()
    app = build_api_index_app(runtime=runtime)
    uvicorn.run(app, host=host, port=port, log_config=None)


__all__ = [
    "DEFAULT_MAX_BODY_BYTES",
    "DEFAULT_MAX_BULK_BODY_BYTES",
    "DEFAULT_MAX_BULK_REPOS",
    "DEFAULT_MAX_WEBHOOK_BYTES",
    "DEFAULT_READYZ_EMBED_TIMEOUT_SECONDS",
    "DEFAULT_READYZ_PROBE_TIMEOUT_SECONDS",
    "SERVICE_NAME",
    "ApiIndexMetrics",
    "ApiIndexRuntime",
    "OrjsonResponse",
    "authenticate_request",
    "build_api_index_app",
    "build_api_index_runtime_from_env",
    "create_api_index_metrics",
    "default_server_settings",
    "enforce_token_rate_limit",
    "error_response",
    "format_iso",
    "get_effective_settings",
    "orjson_response",
    "parse_pagination_params",
    "parse_positive_int",
    "read_bounded_bytes",
    "read_bounded_json",
    "sanitize_actor_header",
    "serialize_admin_repo",
    "serialize_audit_event",
    "serialize_client_repo",
    "serialize_discovery_source",
    "serialize_forge_credential",
    "serialize_job",
    "serialize_retained_snapshot",
    "serialize_settings",
    "serialize_snapshot",
    "serialize_snapshot_history_item",
    "serialize_token",
    "serve_api_index",
]
