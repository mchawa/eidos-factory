"""Client read-only snapshot distribution and embedding proxy FastAPI router for api-index."""

from __future__ import annotations

import contextlib
import re
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import ValidationError

from api_index.api.app import (
    ApiIndexRuntime,
    authenticate_request,
    enforce_token_rate_limit,
    error_response,
    get_effective_settings,
    orjson_response,
    parse_pagination_params,
    parse_positive_int,
    read_bounded_json,
    serialize_client_repo,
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
    PortalTicketError,
    build_portal_headers,
    check_raw_portal_path,
    effective_portal_enabled,
    resolve_portal_asset,
    resolve_portal_csp_origin,
)
from factory_core.storage import ObjectNotFoundError, StorageError, validate_portal_asset_path

_SNAPSHOT_SHA_QUERY_RE = re.compile(r"\A(?:latest|[0-9a-fA-F]{7,64})\Z")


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
        return error_response("Invalid portal asset path.", status_code=400)
    except KeyError:
        return error_response("Portal asset not found.", status_code=404)

    clean_prefix = portal_prefix.strip().rstrip("/")
    object_key = f"{clean_prefix}/{rel_path}"
    origin = resolve_portal_csp_origin(request, public_api_url=public_api_url)

    if request.method == "HEAD":
        try:
            meta = await runtime.snapshot_store.head_object(object_key)
        except StorageError:
            return error_response("Portal object storage is temporarily unavailable.", status_code=503)
        if meta is None:
            return error_response("Portal asset not found.", status_code=404)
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
        return error_response("Portal asset not found.", status_code=404)
    except StorageError:
        return error_response("Portal object storage is temporarily unavailable.", status_code=503)

    headers = build_portal_headers(rel_path=rel_path, content_type=content_type, origin=origin)
    return StreamingResponse(
        _chain_stream(first_chunk, stream),
        media_type=content_type.split(";", 1)[0],
        headers=headers,
    )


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
        latest_by_repo = await runtime.store.get_latest_snapshots_for_repos([repo.id for repo in repos])
        items = [serialize_client_repo(repo, latest_snapshot=latest_by_repo.get(repo.id)) for repo in repos]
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

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="not_found")
            return error_response("Repository not found.", status_code=404)

        is_latest_query = sha.lower() == "latest"
        if is_latest_query:
            snapshot = await runtime.store.get_latest_snapshot(parsed_repo_id)
        else:
            snapshot = await runtime.store.get_snapshot_by_sha(parsed_repo_id, sha.lower())

        if snapshot is None:
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="not_found")
            return error_response("Snapshot not found.", status_code=404)

        if encoding_raw == "zstd":
            object_key = snapshot.zstd_object_key
            wire_sha = snapshot.zstd_sha256
            wire_bytes = snapshot.zstd_bytes
        else:
            object_key = snapshot.gzip_object_key
            wire_sha = snapshot.gzip_sha256
            wire_bytes = snapshot.gzip_bytes

        etag = f'"{snapshot.uncompressed_sha256}"'
        stream_cache_control = "no-cache" if is_latest_query else "public, max-age=31536000, immutable"
        common_headers = {
            "ETag": etag,
            "X-Eidos-Repo-Id": str(snapshot.repo_id),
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
            runtime.metrics.snapshot_downloads.inc(encoding=encoding_raw, outcome="not_found")
            return error_response("Snapshot artifact is no longer available in object storage.", status_code=404)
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

    @router.post("/v1/repos/{repo_id}/portal/ticket")
    async def create_portal_ticket(request: Request, repo_id: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id")
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        try:
            principal.require_repo_access(parsed_repo_id)
        except AuthError as exc:
            return error_response(exc.message, status_code=exc.status_code)

        payload_or_err = await read_bounded_json(request, max_bytes=runtime.max_body_bytes, allow_empty=True)
        if isinstance(payload_or_err, Response):
            return payload_or_err
        try:
            ticket_req = PortalTicketRequest.model_validate(payload_or_err)
        except ValidationError as exc:
            return error_response(format_validation_error(exc), status_code=400)

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response("Portal hosting is disabled for this repository.", status_code=404)

        snapshot = (
            await runtime.store.get_latest_snapshot(parsed_repo_id)
            if ticket_req.sha is None
            else await runtime.store.get_snapshot_by_sha(parsed_repo_id, ticket_req.sha)
        )
        if snapshot is None or not snapshot.portal_prefix:
            return error_response("Portal bundle is not available for this repository.", status_code=404)

        ticket, expires_at = runtime.get_portal_signer().sign(
            repo_id=repo.id,
            commit_sha=snapshot.commit_sha,
            ttl_seconds=runtime.portal_ticket_ttl_seconds,
        )
        return orjson_response(
            {
                "ticket": ticket,
                "repo_id": repo.id,
                "commit_sha": snapshot.commit_sha,
                "portal_prefix": snapshot.portal_prefix,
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

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id")
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        try:
            principal.require_repo_access(parsed_repo_id)
        except AuthError as exc:
            return error_response(exc.message, status_code=exc.status_code)

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response("Portal hosting is disabled for this repository.", status_code=404)

        return RedirectResponse(
            url=f"/v1/repos/{parsed_repo_id}/portal/",
            status_code=302,
            headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"},
        )

    @router.get("/v1/repos/{repo_id}/portal/{asset_path:path}")
    async def get_repo_portal_asset(request: Request, repo_id: str, asset_path: str) -> Response:
        principal_or_err = await authenticate_request(request, runtime)
        if isinstance(principal_or_err, Response):
            return principal_or_err
        principal = principal_or_err

        repo_id_or_err = parse_positive_int(repo_id, label="repo_id")
        if isinstance(repo_id_or_err, Response):
            return repo_id_or_err
        parsed_repo_id = repo_id_or_err

        try:
            principal.require_repo_access(parsed_repo_id)
        except AuthError as exc:
            return error_response(exc.message, status_code=exc.status_code)

        raw_err = check_raw_portal_path(request, marker="/portal/")
        if raw_err is not None:
            return error_response(raw_err, status_code=400)

        repo = await runtime.store.get_repo(parsed_repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response("Portal hosting is disabled for this repository.", status_code=404)

        snapshot = await runtime.store.get_latest_snapshot(parsed_repo_id)
        if snapshot is None or not snapshot.portal_prefix:
            return error_response("Portal bundle is not available for this repository.", status_code=404)

        return await _stream_portal_asset(
            request,
            runtime,
            portal_prefix=snapshot.portal_prefix,
            raw_asset_path=asset_path,
            public_api_url=settings.public_api_url,
        )

    @router.get("/v1/portal/{ticket}")
    async def redirect_ticket_portal_root(ticket: str) -> Response:
        try:
            verified = runtime.get_portal_signer().verify(ticket)
        except PortalTicketError:
            return error_response("Invalid or expired portal ticket.", status_code=401)
        repo = await runtime.store.get_repo(verified.repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response("Portal hosting is disabled for this repository.", status_code=404)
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
            return error_response("Invalid or expired portal ticket.", status_code=401)

        raw_err = check_raw_portal_path(request, marker="/v1/portal/")
        if raw_err is not None:
            return error_response(raw_err, status_code=400)

        repo = await runtime.store.get_repo(verified.repo_id)
        if repo is None or not repo.enabled:
            return error_response("Repository not found.", status_code=404)
        settings = await get_effective_settings(runtime.store)
        if not effective_portal_enabled(repo, settings):
            return error_response("Portal hosting is disabled for this repository.", status_code=404)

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

        rate_err = await enforce_token_rate_limit(principal, runtime)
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

        settings = await get_effective_settings(runtime.store)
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
