"""Client read-only snapshot distribution and embedding proxy FastAPI router for api-index."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import ValidationError

from api_index.api.app import (
    ApiIndexRuntime,
    authenticate_request,
    enforce_token_rate_limit,
    error_response,
    format_iso,
    get_effective_settings,
    orjson_response,
    parse_pagination_params,
    parse_positive_int,
    read_bounded_json,
    serialize_client_repo,
    serialize_retained_snapshot,
    serialize_snapshot_history_item,
)
from api_index.api.schemas import (
    MAX_EMBED_TEXT_CHARS,
    MAX_EMBED_TEXTS,
    EmbedRequest,
    PortalTicketRequest,
    format_validation_error,
)
from api_index.services.auth import AuthError
from api_index.services.embed_proxy import EmbedProxyError
from api_index.services.portal import (
    PortalTicketConfigurationError,
    PortalTicketError,
    build_portal_headers,
    check_raw_portal_path,
    effective_portal_enabled,
    resolve_portal_asset,
    resolve_portal_csp_origin,
)
from factory_core.db.types import RepoRecord, SnapshotRecord
from factory_core.security import validate_branch_name
from factory_core.storage import (
    ObjectNotFoundError,
    StorageError,
    validate_portal_asset_path,
    validate_portal_prefix,
)

_NO_STORE_HEADERS: dict[str, str] = {"Cache-Control": "no-store"}
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_POSITIVE_INT_RE = re.compile(r"\A[1-9][0-9]{0,17}\Z")
_SNAPSHOT_SHA_QUERY_RE = re.compile(r"\A(?:latest|[0-9a-f]{7,64})\Z", re.IGNORECASE)
_MAX_SCHEMA_VERSION_LEN = 64
_SCHEMA_VERSION_INVALID_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\s]")


def _parse_schema_version_param(raw: str | None) -> tuple[str | None, Response | None]:
    """Validate optional schema_version query parameter (1..64 printable non-whitespace characters)."""
    if raw is None:
        return None, None
    if not raw or len(raw) > _MAX_SCHEMA_VERSION_LEN or _SCHEMA_VERSION_INVALID_RE.search(raw) is not None:
        return None, error_response(
            f"Invalid 'schema_version' query parameter; expected 1..{_MAX_SCHEMA_VERSION_LEN} printable non-whitespace characters.",
            status_code=400,
        )
    return raw, None


def _dedupe_retained_snapshots(snapshots: Sequence[SnapshotRecord]) -> list[SnapshotRecord]:
    """Deduplicate retained rows by (commit_sha, schema_version), keeping the winning row newest-first."""
    winners: dict[tuple[str, str], SnapshotRecord] = {}
    for snap in snapshots:
        key = (snap.commit_sha.lower(), snap.schema_version)
        existing = winners.get(key)
        if existing is None or (snap.is_latest, snap.built_at, snap.id) > (
            existing.is_latest,
            existing.built_at,
            existing.id,
        ):
            winners[key] = snap
    deduped = list(winners.values())
    deduped.sort(key=lambda s: (s.built_at, s.id), reverse=True)
    return deduped


def _etag_matches_if_none_match(header_value: str, *, etag: str, raw_sha256: str) -> bool:
    """Evaluate RFC 9110 If-None-Match header against the snapshot ETag or raw SHA-256."""
    cleaned = header_value.strip()
    if not cleaned:
        return False
    for raw_item in cleaned.split(","):
        token = raw_item.strip()
        if not token:
            continue
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token in (etag, raw_sha256):
            return True
    return False


async def _chain_stream(first_chunk: bytes | None, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Yield a primed first chunk followed by remaining chunks, closing the underlying stream on exit."""
    try:
        if first_chunk is not None:
            yield first_chunk
        async for chunk in rest:
            yield chunk
    finally:
        aclose = getattr(rest, "aclose", None)
        if callable(aclose):
            with contextlib.suppress(Exception):
                await aclose()


async def _stream_portal_asset(
    request: Request,
    runtime: ApiIndexRuntime,
    *,
    portal_prefix: str,
    raw_asset_path: str,
    public_api_url: str | None = None,
) -> Response:
    """Validate asset path and MIME allowlist, then stream (or HEAD) the portal file with CSP sandbox headers."""
    try:
        rel_path, content_type = resolve_portal_asset(raw_asset_path)
        validate_portal_asset_path(rel_path)
    except StorageError:
        return error_response("Invalid portal asset path.", status_code=400, headers=_NO_STORE_HEADERS)
    except KeyError:
        return error_response("Portal asset not found.", status_code=404, headers=_NO_STORE_HEADERS)

    clean_prefix = portal_prefix.strip().rstrip("/")
    object_key = f"{clean_prefix}/{rel_path}"
    origin = resolve_portal_csp_origin(
        request,
        public_api_url=public_api_url,
        trust_proxy_headers=runtime.trust_proxy_headers,
    )

    if request.method == "HEAD":
        try:
            meta = await runtime.snapshot_store.head_object(object_key)
        except StorageError:
            return error_response("Portal object storage is temporarily unavailable.", status_code=503)
        if meta is None:
            return error_response("Portal asset not found.", status_code=404, headers=_NO_STORE_HEADERS)
        headers = build_portal_headers(
            rel_path=rel_path,
            content_type=content_type,
            origin=origin,
            etag=meta.etag,
            content_length=meta.size_bytes,
        )
        return Response(status_code=200, headers=headers)

    stream = runtime.snapshot_store.get_object_stream(object_key)
    try:
        first_chunk = await anext(stream, None)
    except ObjectNotFoundError:
        return error_response("Portal asset not found.", status_code=404, headers=_NO_STORE_HEADERS)
    except StorageError:
        return error_response("Portal object storage is temporarily unavailable.", status_code=503)

    headers = build_portal_headers(rel_path=rel_path, content_type=content_type, origin=origin)
    return StreamingResponse(
        _chain_stream(first_chunk, stream),
        media_type=content_type.split(";", 1)[0],
        headers=headers,
    )


async def _retained_snapshot_summaries(
    runtime: ApiIndexRuntime,
    repo: RepoRecord,
    *,
    exclude_snapshot_ids: Collection[int] | None = None,
    exclude_commit_schema: tuple[str, str] | None = None,
    default_max_snapshots: int | None = None,
    branch: str | None = None,
    schema_version: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch compact retained snapshot summaries for one authorized enabled repo."""
    if repo.max_snapshots is not None:
        effective_max = repo.max_snapshots
    elif default_max_snapshots is not None:
        effective_max = default_max_snapshots
    else:
        settings = await get_effective_settings(runtime.store)
        effective_max = settings.default_max_snapshots
    retained_map = await runtime.store.list_snapshots_for_repos(
        [repo.id],
        max_per_repo={repo.id: effective_max},
        default_limit=effective_max,
        exclude_snapshot_ids=exclude_snapshot_ids,
        branch=branch,
        schema_version=schema_version,
    )
    retained = _dedupe_retained_snapshots(retained_map.get(repo.id, []))
    if exclude_commit_schema is not None:
        excl_sha, excl_sv = exclude_commit_schema
        retained = [snap for snap in retained if (snap.commit_sha.lower(), snap.schema_version) != (excl_sha, excl_sv)]
    return [serialize_retained_snapshot(snap) for snap in retained]


def _parse_branch_query_param(
    request: Request,
    *,
    headers: Mapping[str, str] | None = None,
) -> tuple[str | None, Response | None]:
    """Validate optional branch query parameter (reject control chars; treat only None/empty/ASCII spaces as omitted)."""
    raw_branch = request.query_params.get("branch")
    if raw_branch is None:
        return None, None
    if _CONTROL_CHARS_RE.search(raw_branch) is not None:
        return None, error_response(
            "Invalid 'branch' query parameter: control characters are not allowed.",
            status_code=400,
            headers=headers,
        )
    cleaned = raw_branch.strip(" ")
    if not cleaned:
        return None, None
    try:
        return validate_branch_name(cleaned), None
    except ValueError as exc:
        return None, error_response(f"Invalid 'branch' query parameter: {exc}", status_code=400, headers=headers)


def _parse_portal_ref_params(
    request: Request,
    *,
    headers: Mapping[str, str] | None = None,
) -> tuple[str | None, str | None, Response | None]:
    """Validate optional branch and sha query parameters for portal routes."""
    explicit_branch, branch_err = _parse_branch_query_param(request, headers=headers)
    if branch_err is not None:
        return None, None, branch_err

    raw_sha = request.query_params.get("sha")
    if raw_sha is None:
        return explicit_branch, None, None
    if _CONTROL_CHARS_RE.search(raw_sha) is not None:
        return (
            None,
            None,
            error_response(
                "Invalid 'sha' query parameter; expected 'latest' or a hex commit SHA.",
                status_code=400,
                headers=headers,
            ),
        )
    cleaned_sha = raw_sha.strip(" ")
    if not cleaned_sha:
        return explicit_branch, None, None
    if not _SNAPSHOT_SHA_QUERY_RE.fullmatch(cleaned_sha):
        return (
            None,
            None,
            error_response(
                "Invalid 'sha' query parameter; expected 'latest' or a hex commit SHA.",
                status_code=400,
                headers=headers,
            ),
        )
    return explicit_branch, cleaned_sha.lower(), None


def _parse_optional_bool_param(
    request: Request,
    name: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> tuple[bool | None, Response | None]:
    """Parse an optional boolean query parameter accepting 'true' or 'false' (case-insensitive)."""
    raw = request.query_params.get(name)
    if raw is None:
        return None, None
    if _CONTROL_CHARS_RE.search(raw) is not None:
        return None, error_response(
            f"Invalid '{name}' query parameter; expected 'true' or 'false'.",
            status_code=400,
            headers=headers,
        )
    cleaned = raw.strip(" ")
    if not cleaned:
        return None, None
    lowered = cleaned.lower()
    if lowered == "true":
        return True, None
    if lowered == "false":
        return False, None
    return None, error_response(
        f"Invalid '{name}' query parameter; expected 'true' or 'false'.",
        status_code=400,
        headers=headers,
    )


def _parse_limit_param(
    request: Request,
    *,
    default_limit: int = 25,
    max_limit: int = 100,
    headers: Mapping[str, str] | None = None,
) -> tuple[int, Response | None]:
    """Parse an optional 'limit' query parameter strictly within [1, max_limit] without inspecting offset."""
    raw_limit = request.query_params.get("limit")
    if raw_limit is None:
        return default_limit, None
    if _CONTROL_CHARS_RE.search(raw_limit) is not None:
        return 0, error_response(
            f"'limit' must be an integer between 1 and {max_limit}.",
            status_code=400,
            headers=headers,
        )
    cleaned = raw_limit.strip(" ")
    if not cleaned:
        return default_limit, None
    if not _POSITIVE_INT_RE.fullmatch(cleaned):
        return 0, error_response(
            f"'limit' must be an integer between 1 and {max_limit}.",
            status_code=400,
            headers=headers,
        )
    limit = int(cleaned)
    if limit > max_limit:
        return 0, error_response(
            f"'limit' must be an integer between 1 and {max_limit}.",
            status_code=400,
            headers=headers,
        )
    return limit, None


async def _resolve_portal_snapshot(
    runtime: ApiIndexRuntime,
    repo: RepoRecord,
    *,
    branch: str | None,
    sha: str | None,
) -> SnapshotRecord | None:
    if sha is None or sha == "latest":
        target_branch = branch or repo.default_branch
        return await runtime.store.get_latest_snapshot(repo.id, branch=target_branch)
    return await runtime.store.get_snapshot_by_sha(repo.id, sha, branch=branch)


def build_client_router(runtime: ApiIndexRuntime) -> APIRouter:
    """Build FastAPI APIRouter for snapshots, embeddings, and static Eidos Portal serving."""
    router = APIRouter()

    @router.get("/v1/repos")
    async def list_client_repos(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        paging = parse_pagination_params(request, default_limit=500, max_limit=500)
        if isinstance(paging, Response):
            return paging
        limit, offset = paging

        scoped_ids: list[int] | None
        if principal.role == "admin" or principal.scope_mode == "all_repos":
            scoped_ids = None
        else:
            scoped_ids = sorted(principal.repo_ids)

        total = await runtime.store.count_repos(enabled_only=True, repo_ids=scoped_ids)
        repos = await runtime.store.list_repos(
            enabled_only=True,
            repo_ids=scoped_ids,
            limit=limit,
            offset=offset,
        )
        if not repos:
            return orjson_response({"items": [], "total": total, "limit": limit, "offset": offset})

        page_ids = [repo.id for repo in repos]
        if any(repo.max_snapshots is None for repo in repos):
            settings = await get_effective_settings(runtime.store)
            default_max = settings.default_max_snapshots
        else:
            default_max = 5
        max_per_repo = {
            repo.id: (repo.max_snapshots if repo.max_snapshots is not None else default_max) for repo in repos
        }
        branch_latest_by_repo, retained_by_repo = await asyncio.gather(
            runtime.store.get_branch_latest_snapshots_for_repos(page_ids),
            runtime.store.list_snapshots_for_repos(
                page_ids,
                max_per_repo=max_per_repo,
                default_limit=default_max,
            ),
        )
        items: list[dict[str, Any]] = []
        for repo in repos:
            branch_snapshots = branch_latest_by_repo.get(repo.id, [])
            retained = retained_by_repo.get(repo.id, [])
            latest_snapshot = next(
                (snap for snap in branch_snapshots if snap.branch == repo.default_branch),
                None,
            )
            items.append(
                serialize_client_repo(
                    repo,
                    latest_snapshot=latest_snapshot,
                    branch_snapshots=branch_snapshots,
                    available_snapshots=_dedupe_retained_snapshots(retained),
                )
            )
        return orjson_response({"items": items, "total": total, "limit": limit, "offset": offset})

    @router.get("/v1/repos/{repo_id}/index-snapshot")
    async def get_index_snapshot(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id")
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        encoding_raw = str(request.query_params.get("encoding") or "zstd").strip().lower()
        encoding_metric = encoding_raw if encoding_raw in ("zstd", "gzip") else "invalid"

        # Enforce repository scope BEFORE looking up repo/snapshot to prevent existence oracles.
        try:
            principal.require_repo_access(parsed_repo_id)
        except AuthError as exc:
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_metric, outcome="forbidden")
            return error_response(exc.message, status_code=exc.status_code)

        sha = str(request.query_params.get("sha") or "latest").strip()
        if not _SNAPSHOT_SHA_QUERY_RE.fullmatch(sha):
            return error_response(
                "Invalid 'sha' query parameter; expected 'latest' or a hex commit SHA.",
                status_code=400,
            )

        if encoding_raw not in ("zstd", "gzip"):
            return error_response("Unsupported 'encoding'; expected 'zstd' or 'gzip'.", status_code=400)

        explicit_branch, branch_err = _parse_branch_query_param(request)
        if branch_err is not None:
            return branch_err

        schema_version, schema_err = _parse_schema_version_param(request.query_params.get("schema_version"))
        if schema_err is not None:
            return schema_err

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="not_found")
            return error_response(
                "Repository not found.",
                status_code=404,
                headers={"Cache-Control": "no-store"},
            )

        is_latest_query = sha.lower() == "latest"
        avail_branch_filter: str | None = None
        if is_latest_query:
            target_branch = explicit_branch or repo.default_branch
            avail_branch_filter = target_branch
            snapshot = await runtime.store.get_latest_snapshot(
                parsed_repo_id,
                branch=target_branch,
                schema_version=schema_version,
            )
        else:
            avail_branch_filter = explicit_branch
            snapshot = await runtime.store.get_snapshot_by_sha(
                parsed_repo_id,
                sha.lower(),
                branch=explicit_branch,
                schema_version=schema_version,
            )

        if snapshot is None:
            available_snapshots = await _retained_snapshot_summaries(
                runtime,
                repo,
                branch=avail_branch_filter,
                schema_version=schema_version,
            )
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="not_found")
            return error_response(
                "Snapshot not found.",
                status_code=404,
                headers={"Cache-Control": "no-store"},
                extra={"available_snapshots": available_snapshots},
            )

        if encoding_raw == "zstd":
            object_key = snapshot.zstd_object_key
            wire_sha = snapshot.zstd_sha256
            wire_bytes = snapshot.zstd_bytes
        else:
            object_key = snapshot.gzip_object_key
            wire_sha = snapshot.gzip_sha256
            wire_bytes = snapshot.gzip_bytes

        etag = f'"{snapshot.uncompressed_sha256}"'
        stream_cache_control = "no-cache" if is_latest_query else "private, max-age=31536000, immutable"
        common_headers = {
            "ETag": etag,
            "Vary": "Authorization",
            "X-Eidos-Repo-Id": str(snapshot.repo_id),
            "X-Eidos-Branch": snapshot.branch,
            "X-Eidos-Commit-Sha": snapshot.commit_sha,
            "X-Eidos-Snapshot-Sha256": snapshot.uncompressed_sha256,
            "X-Eidos-Snapshot-Wire-Sha256": wire_sha,
            "X-Eidos-Snapshot-Encoding": encoding_raw,
            "X-Eidos-Snapshot-Uncompressed-Bytes": str(snapshot.uncompressed_bytes),
            "X-Eidos-Schema-Version": snapshot.schema_version,
            "X-Eidos-Embedding-Schema-Version": snapshot.embedding_schema_version,
            "X-Eidos-Has-Embeddings": "true" if snapshot.has_embeddings else "false",
        }

        # Evaluate If-None-Match (304) FIRST before generating any 302 presigned redirect or reading object storage.
        if_none_match = request.headers.get("if-none-match", "")
        if _etag_matches_if_none_match(if_none_match, etag=etag, raw_sha256=snapshot.uncompressed_sha256):
            headers_304 = {**common_headers, "Cache-Control": stream_cache_control}
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="not_modified")
            return Response(status_code=304, headers=headers_304)

        settings = await get_effective_settings(runtime.store)
        if settings.presigned_redirect_enabled:
            presigned_url = runtime.snapshot_store.presign_get_url(
                object_key,
                expires_seconds=settings.presigned_ttl_seconds,
                response_content_type="application/octet-stream",
            )
            if presigned_url is not None:
                headers_302 = {
                    **common_headers,
                    "Cache-Control": "private, no-store",
                }
                runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="redirect")
                return RedirectResponse(url=presigned_url, status_code=302, headers=headers_302)

        stream = runtime.snapshot_store.get_object_stream(object_key)
        try:
            first_chunk = await anext(stream, None)
        except ObjectNotFoundError:
            available_snapshots = await _retained_snapshot_summaries(
                runtime,
                repo,
                exclude_snapshot_ids=(snapshot.id,),
                exclude_commit_schema=(snapshot.commit_sha.lower(), snapshot.schema_version),
                default_max_snapshots=settings.default_max_snapshots,
                branch=avail_branch_filter,
                schema_version=schema_version,
            )
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="not_found")
            return error_response(
                "Snapshot artifact is no longer available in object storage.",
                status_code=404,
                headers={"Cache-Control": "no-store"},
                extra={"available_snapshots": available_snapshots},
            )
        except StorageError:
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="error")
            return error_response("Snapshot object storage is temporarily unavailable.", status_code=503)

        headers_200 = {
            **common_headers,
            "Cache-Control": stream_cache_control,
            "Content-Length": str(wire_bytes),
        }
        runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="stream")
        return StreamingResponse(
            _chain_stream(first_chunk, stream),
            media_type="application/octet-stream",
            headers=headers_200,
        )

    @router.get("/v1/repos/{repo_id}/snapshots")
    async def list_repo_snapshots(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id", headers=_NO_STORE_HEADERS)
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        # Enforce repository scope BEFORE looking up repo/snapshots to prevent existence oracles.
        try:
            principal.require_repo_access(parsed_repo_id)
        except AuthError as exc:
            return error_response(exc.message, status_code=exc.status_code, headers=_NO_STORE_HEADERS)

        explicit_branch, branch_err = _parse_branch_query_param(request, headers=_NO_STORE_HEADERS)
        if branch_err is not None:
            return branch_err

        has_portal, bool_err = _parse_optional_bool_param(request, "has_portal", headers=_NO_STORE_HEADERS)
        if bool_err is not None:
            return bool_err

        limit, limit_err = _parse_limit_param(
            request,
            default_limit=25,
            max_limit=100,
            headers=_NO_STORE_HEADERS,
        )
        if limit_err is not None:
            return limit_err

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404, headers=_NO_STORE_HEADERS)

        snapshots = await runtime.store.list_snapshots(
            parsed_repo_id,
            branch=explicit_branch,
            has_portal=has_portal,
            limit=limit,
        )
        return orjson_response(
            {
                "repo_id": repo.id,
                "default_branch": repo.default_branch,
                "items": [serialize_snapshot_history_item(snap) for snap in snapshots],
                "limit": limit,
            },
            headers=_NO_STORE_HEADERS,
        )

    @router.post("/v1/repos/{repo_id}/portal/ticket")
    async def create_portal_ticket(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id", headers=_NO_STORE_HEADERS)
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        try:
            principal.require_repo_access(parsed_repo_id)
        except AuthError as exc:
            return error_response(exc.message, status_code=exc.status_code, headers=_NO_STORE_HEADERS)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes, allow_empty=True)
        if isinstance(payload_or_err, Response):
            payload_or_err.headers.setdefault("Cache-Control", "no-store")
            return payload_or_err
        try:
            ticket_req = PortalTicketRequest.model_validate(payload_or_err)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400, headers=_NO_STORE_HEADERS)

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404, headers=_NO_STORE_HEADERS)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response(
                "Portal hosting is disabled for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )

        snapshot = await _resolve_portal_snapshot(
            runtime,
            repo,
            branch=ticket_req.branch,
            sha=ticket_req.sha,
        )
        if snapshot is None or not snapshot.portal_prefix or not snapshot.portal_prefix.strip():
            return error_response(
                "Portal bundle is not available for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )

        try:
            canonical_prefix = validate_portal_prefix(
                snapshot.portal_prefix.strip(),
                repo_id=repo.id,
                commit_sha=snapshot.commit_sha,
            )
        except StorageError:
            return error_response(
                "Portal bundle is not available for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )

        try:
            ticket, expires_at = runtime.get_portal_signer().sign(
                repo_id=repo.id,
                commit_sha=snapshot.commit_sha,
                portal_prefix=canonical_prefix,
                ttl_seconds=runtime.portal_ticket_ttl_seconds,
                max_expires_at=principal.expires_at,
            )
        except PortalTicketConfigurationError as exc:
            return error_response(str(exc), status_code=503, headers=_NO_STORE_HEADERS)
        except PortalTicketError as exc:
            return error_response(str(exc), status_code=401, headers=_NO_STORE_HEADERS)
        return orjson_response(
            {
                "ticket": ticket,
                "repo_id": repo.id,
                "branch": snapshot.branch,
                "commit_sha": snapshot.commit_sha,
                "portal_prefix": canonical_prefix,
                "portal_built_at": format_iso(snapshot.portal_built_at),
                "expires_at": expires_at.isoformat(),
                "portal_path": f"/v1/portal/{ticket}/",
            },
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    @router.get("/v1/repos/{repo_id}/portal")
    async def redirect_repo_portal_root(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id", headers=_NO_STORE_HEADERS)
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        try:
            principal.require_repo_access(parsed_repo_id)
        except AuthError as exc:
            return error_response(exc.message, status_code=exc.status_code, headers=_NO_STORE_HEADERS)

        explicit_branch, sha, ref_err = _parse_portal_ref_params(request, headers=_NO_STORE_HEADERS)
        if ref_err is not None:
            return ref_err

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404, headers=_NO_STORE_HEADERS)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response(
                "Portal hosting is disabled for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )

        query_params: dict[str, str] = {}
        if explicit_branch is not None:
            query_params["branch"] = explicit_branch
        if sha is not None:
            query_params["sha"] = sha
        suffix = f"?{urlencode(query_params)}" if query_params else ""
        return RedirectResponse(
            url=f"/v1/repos/{parsed_repo_id}/portal/{suffix}",
            status_code=302,
            headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"},
        )

    @router.get("/v1/repos/{repo_id}/portal/{asset_path:path}")
    async def get_repo_portal_asset(request: Request, repo_id: str, asset_path: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id", headers=_NO_STORE_HEADERS)
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        try:
            principal.require_repo_access(parsed_repo_id)
        except AuthError as exc:
            return error_response(exc.message, status_code=exc.status_code, headers=_NO_STORE_HEADERS)

        explicit_branch, sha, ref_err = _parse_portal_ref_params(request, headers=_NO_STORE_HEADERS)
        if ref_err is not None:
            return ref_err

        raw_err = check_raw_portal_path(request, marker="/portal/")
        if raw_err is not None:
            return error_response(raw_err, status_code=400, headers=_NO_STORE_HEADERS)

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404, headers=_NO_STORE_HEADERS)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response(
                "Portal hosting is disabled for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )

        snapshot = await _resolve_portal_snapshot(
            runtime,
            repo,
            branch=explicit_branch,
            sha=sha,
        )
        if snapshot is None or not snapshot.portal_prefix or not snapshot.portal_prefix.strip():
            return error_response(
                "Portal bundle is not available for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )

        try:
            canonical_prefix = validate_portal_prefix(
                snapshot.portal_prefix.strip(),
                repo_id=repo.id,
                commit_sha=snapshot.commit_sha,
            )
        except StorageError:
            return error_response(
                "Portal bundle is not available for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )

        return await _stream_portal_asset(
            request,
            runtime,
            portal_prefix=canonical_prefix,
            raw_asset_path=asset_path,
            public_api_url=settings.public_api_url,
        )

    @router.get("/v1/portal/{ticket}")
    async def redirect_ticket_portal_root(ticket: str) -> Response:
        try:
            verified = runtime.get_portal_signer().verify(ticket)
        except PortalTicketError:
            return error_response("Invalid or expired portal ticket.", status_code=401, headers=_NO_STORE_HEADERS)
        repo = await runtime.store.get_repo(verified.repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404, headers=_NO_STORE_HEADERS)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response(
                "Portal hosting is disabled for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )
        return RedirectResponse(
            url=f"/v1/portal/{ticket}/",
            status_code=302,
            headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"},
        )

    @router.get("/v1/portal/{ticket}/{asset_path:path}")
    async def get_ticket_portal_asset(request: Request, ticket: str, asset_path: str) -> Response:
        try:
            verified = runtime.get_portal_signer().verify(ticket)
        except PortalTicketError:
            return error_response("Invalid or expired portal ticket.", status_code=401, headers=_NO_STORE_HEADERS)

        raw_err = check_raw_portal_path(request, marker="/v1/portal/")
        if raw_err is not None:
            return error_response(raw_err, status_code=400, headers=_NO_STORE_HEADERS)

        repo = await runtime.store.get_repo(verified.repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404, headers=_NO_STORE_HEADERS)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response(
                "Portal hosting is disabled for this repository.",
                status_code=404,
                headers=_NO_STORE_HEADERS,
            )

        return await _stream_portal_asset(
            request,
            runtime,
            portal_prefix=verified.portal_prefix,
            raw_asset_path=asset_path,
            public_api_url=settings.public_api_url,
        )

    @router.post("/v1/embed")
    async def post_embed(request: Request) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        settings = await get_effective_settings(runtime.store)

        rate_err = await enforce_token_rate_limit(principal, runtime, settings=settings)
        if rate_err is not None:
            runtime.metrics.embed_requests.inc(outcome="rate_limited")
            return rate_err

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes)
        if isinstance(payload_or_err, Response):
            return payload_or_err

        try:
            embed_req = EmbedRequest.model_validate(payload_or_err)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)

        if not settings.enable_embeddings:
            runtime.metrics.embed_requests.inc(outcome="disabled")
            return error_response("Remote embeddings are disabled by server settings.", status_code=503)

        try:
            result = await runtime.embed_proxy.embed(texts=embed_req.texts, is_query=embed_req.is_query)
        except EmbedProxyError as exc:
            outcome = "unavailable" if exc.status_code in (503, 504) else "error"
            runtime.metrics.embed_requests.inc(outcome=outcome)
            headers = {"Retry-After": exc.retry_after} if exc.retry_after else None
            return error_response(exc.message, status_code=exc.status_code, headers=headers)

        runtime.metrics.embed_requests.inc(outcome="ok")
        return orjson_response(result)

    return router


__all__ = [
    "MAX_EMBED_TEXTS",
    "MAX_EMBED_TEXT_CHARS",
    "build_client_router",
]
