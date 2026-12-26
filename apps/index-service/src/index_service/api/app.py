"""Starlette ASGI HTTP layer for DB-free multi-repo index snapshots, warm embeddings, webhooks, and context queries."""

from __future__ import annotations

import contextlib
import hmac
import os
import re
import stat
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from pathlib import Path
from typing import Any, BinaryIO, Literal

import anyio
import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from factory_core.contracts.index import IndexServiceError
from factory_core.forge_broker import (
    ForgeBrokerError,
    ForgeConfigurationError,
    ForgeWebhookAuthError,
    GitHubForgeBroker,
    GitLabForgeBroker,
)
from index_service.services.embeddings import EmbeddingServer, EmbeddingServerError
from index_service.services.service import ReadOnlyIndexService
from index_service.services.snapshots import IndexSnapshotBuilder

DEFAULT_MAX_INDEX_BODY_BYTES = 256 * 1024
_DEFAULT_MAX_WEBHOOK_BYTES = 1024 * 1024
_STREAM_CHUNK_BYTES = 256 * 1024
_POSITIVE_INT_RE = re.compile(r"\A[1-9][0-9]{0,17}\Z")
_SNAPSHOT_SHA_QUERY_RE = re.compile(r"\A(?:latest|[0-9a-fA-F]{7,64})\Z")


def _authenticate_bearer(
    request: Request,
    *,
    api_token_env: str,
    read_token_env: str,
    host_env: Mapping[str, str] | None,
) -> Literal["admin", "read"] | None:
    """Authenticate Bearer header against admin FACTORY_API_TOKEN or read-only INDEX_READ_TOKEN."""
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return None
    supplied = auth[7:].strip()
    if not supplied:
        return None
    supplied_b = supplied.encode("utf-8")

    source = os.environ if host_env is None else host_env
    admin_tok = source.get(api_token_env, "").strip()
    if admin_tok and hmac.compare_digest(supplied_b, admin_tok.encode("utf-8")):
        return "admin"

    read_tok = source.get(read_token_env, "").strip()
    if read_tok and hmac.compare_digest(supplied_b, read_tok.encode("utf-8")):
        return "read"

    return None


def _require_read_or_admin(
    request: Request,
    *,
    api_token_env: str,
    read_token_env: str,
    host_env: Mapping[str, str] | None,
) -> JSONResponse | None:
    role = _authenticate_bearer(
        request,
        api_token_env=api_token_env,
        read_token_env=read_token_env,
        host_env=host_env,
    )
    if role is None:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    return None


def _require_admin_only(
    request: Request,
    *,
    api_token_env: str,
    read_token_env: str,
    host_env: Mapping[str, str] | None,
) -> JSONResponse | None:
    role = _authenticate_bearer(
        request,
        api_token_env=api_token_env,
        read_token_env=read_token_env,
        host_env=host_env,
    )
    if role is None:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    if role != "admin":
        return JSONResponse(
            {"error": "Forbidden: read-only INDEX_READ_TOKEN cannot access administrative or rebuild endpoints."},
            status_code=403,
        )
    return None


async def _read_bounded_bytes(request: Request, *, max_bytes: int) -> bytes | JSONResponse:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return JSONResponse({"error": "Request body exceeds maximum size."}, status_code=413)
        chunks.append(chunk)
    return b"".join(chunks)


async def _read_bounded_json(
    request: Request,
    *,
    max_bytes: int,
    allow_empty: bool = False,
) -> dict[str, Any] | JSONResponse:
    raw = await _read_bounded_bytes(request, max_bytes=max_bytes)
    if isinstance(raw, JSONResponse):
        return raw
    if not raw.strip() and allow_empty:
        return {}
    try:
        payload = orjson.loads(raw)
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        return JSONResponse({"error": "Request body must be valid JSON."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Request body must be a JSON object."}, status_code=400)
    return payload


def _parse_repo_id_param(raw: str) -> int | JSONResponse:
    if not _POSITIVE_INT_RE.fullmatch(raw):
        return JSONResponse({"error": "Invalid repo_id; expected a positive integer."}, status_code=400)
    return int(raw)


def _open_binary(path: Path) -> BinaryIO:
    return path.open("rb")


async def _stream_file_path(path: Path) -> AsyncIterator[bytes]:
    handle = await anyio.to_thread.run_sync(_open_binary, path)
    try:
        while True:
            chunk = await anyio.to_thread.run_sync(handle.read, _STREAM_CHUNK_BYTES)
            if not chunk:
                break
            yield chunk
    finally:
        with contextlib.suppress(OSError):
            await anyio.to_thread.run_sync(handle.close)


def build_index_http_app(
    service: ReadOnlyIndexService | None = None,
    *,
    snapshot_builder: IndexSnapshotBuilder | None = None,
    embedding_server: EmbeddingServer | None = None,
    api_token_env: str = "FACTORY_API_TOKEN",
    read_token_env: str = "INDEX_READ_TOKEN",
    max_body_bytes: int = DEFAULT_MAX_INDEX_BODY_BYTES,
    max_webhook_bytes: int = _DEFAULT_MAX_WEBHOOK_BYTES,
    host_env: Mapping[str, str] | None = None,
) -> Starlette:
    """Create the Starlette ASGI HTTP server exposing CTR-FACTORY-INDEX-API."""
    if max_body_bytes < 1:
        raise ValueError("max_body_bytes must be >= 1.")
    if max_webhook_bytes < 1:
        raise ValueError("max_webhook_bytes must be >= 1.")

    resolved_builder = snapshot_builder or (service.snapshot_builder if service is not None else None)
    resolved_service = service or ReadOnlyIndexService(snapshot_builder=resolved_builder)

    @contextlib.asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncGenerator[None]:
        if resolved_builder is not None:
            resolved_builder.start_poller()
        try:
            yield
        finally:
            if embedding_server is not None:
                await embedding_server.aclose()
            if resolved_builder is not None:
                await resolved_builder.aclose()

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "eidos-factory-index",
                "repo_count": len(resolved_builder.list_repos()) if resolved_builder is not None else 0,
                "embeddings_enabled": embedding_server.enabled if embedding_server is not None else False,
                "embeddings_ready": embedding_server.is_ready if embedding_server is not None else False,
            }
        )

    async def list_repos_endpoint(request: Request) -> JSONResponse:
        auth_err = _require_read_or_admin(
            request,
            api_token_env=api_token_env,
            read_token_env=read_token_env,
            host_env=host_env,
        )
        if auth_err is not None:
            return auth_err
        if resolved_builder is None:
            return JSONResponse({"items": []})
        return JSONResponse({"items": resolved_builder.list_repo_summaries()})

    async def get_snapshot_endpoint(request: Request) -> Response:
        auth_err = _require_read_or_admin(
            request,
            api_token_env=api_token_env,
            read_token_env=read_token_env,
            host_env=host_env,
        )
        if auth_err is not None:
            return auth_err
        if resolved_builder is None:
            return JSONResponse({"error": "Snapshot serving is not configured."}, status_code=404)

        parsed_id = _parse_repo_id_param(str(request.path_params.get("repo_id", "")))
        if isinstance(parsed_id, JSONResponse):
            return parsed_id

        sha = str(request.query_params.get("sha") or "latest").strip()
        if not _SNAPSHOT_SHA_QUERY_RE.fullmatch(sha):
            return JSONResponse({"error": "Invalid 'sha' query parameter."}, status_code=400)

        encoding = str(request.query_params.get("encoding") or "zstd").strip().lower()
        if encoding not in ("zstd", "gzip"):
            return JSONResponse({"error": "Unsupported 'encoding'; expected 'zstd' or 'gzip'."}, status_code=400)

        try:
            found = resolved_builder.store.get_snapshot(parsed_id, sha, encoding=encoding)  # type: ignore[arg-type]
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)

        if found is None:
            return JSONResponse({"error": "Snapshot not found."}, status_code=404)

        manifest, artifact_path = found
        wire_sha = manifest.wire_sha256_zstd if encoding == "zstd" else manifest.wire_sha256_gzip
        wire_bytes = manifest.wire_bytes_zstd if encoding == "zstd" else manifest.wire_bytes_gzip
        etag = f'"{manifest.uncompressed_sha256}"'
        cache_control = "no-cache" if sha.lower() == "latest" else "public, max-age=31536000, immutable"

        headers = {
            "ETag": etag,
            "Cache-Control": cache_control,
            "X-Eidos-Repo-Id": str(manifest.repo_id),
            "X-Eidos-Commit-Sha": manifest.commit_sha,
            "X-Eidos-Snapshot-Sha256": manifest.uncompressed_sha256,
            "X-Eidos-Snapshot-Wire-Sha256": wire_sha,
            "X-Eidos-Snapshot-Encoding": encoding,
            "X-Eidos-Snapshot-Uncompressed-Bytes": str(manifest.uncompressed_bytes),
            "X-Eidos-Schema-Version": manifest.schema_version,
            "X-Eidos-Embedding-Schema-Version": manifest.embedding_schema_version,
            "X-Eidos-Has-Embeddings": "true" if manifest.has_embeddings else "false",
        }

        if_none_match = request.headers.get("if-none-match", "").strip()
        if if_none_match and (if_none_match == etag or if_none_match == manifest.uncompressed_sha256):
            return Response(status_code=304, headers=headers)

        try:
            st = await anyio.to_thread.run_sync(artifact_path.stat)
        except OSError:
            return JSONResponse({"error": "Snapshot artifact is no longer available."}, status_code=404)
        if not stat.S_ISREG(st.st_mode):
            return JSONResponse({"error": "Snapshot artifact is no longer available."}, status_code=404)

        headers["Content-Length"] = str(wire_bytes)
        return StreamingResponse(
            _stream_file_path(artifact_path),
            media_type="application/octet-stream",
            headers=headers,
        )

    async def rebuild_snapshot_endpoint(request: Request) -> JSONResponse:
        auth_err = _require_admin_only(
            request,
            api_token_env=api_token_env,
            read_token_env=read_token_env,
            host_env=host_env,
        )
        if auth_err is not None:
            return auth_err
        if resolved_builder is None:
            return JSONResponse({"error": "Snapshot builder is not configured."}, status_code=503)

        parsed_id = _parse_repo_id_param(str(request.path_params.get("repo_id", "")))
        if isinstance(parsed_id, JSONResponse):
            return parsed_id

        payload = await _read_bounded_json(request, max_bytes=max_body_bytes, allow_empty=True)
        if isinstance(payload, JSONResponse):
            return payload

        sha = payload.get("sha")
        branch = payload.get("branch")
        wait = payload.get("wait", False)
        if sha is not None and not isinstance(sha, str):
            return JSONResponse({"error": "'sha' must be a string."}, status_code=400)
        if branch is not None and not isinstance(branch, str):
            return JSONResponse({"error": "'branch' must be a string."}, status_code=400)
        if not isinstance(wait, bool):
            return JSONResponse({"error": "'wait' must be a boolean."}, status_code=400)

        try:
            status, manifest = await resolved_builder.enqueue_rebuild(
                parsed_id,
                sha=sha,
                branch=branch,
                wait=wait,
            )
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)

        body: dict[str, Any] = {
            "status": status,
            "repo_id": parsed_id,
            "requested_sha": sha,
            "manifest": manifest.to_dict() if manifest is not None else None,
        }
        return JSONResponse(body, status_code=200 if status == "built" else 202)

    async def embed_endpoint(request: Request) -> JSONResponse:
        auth_err = _require_read_or_admin(
            request,
            api_token_env=api_token_env,
            read_token_env=read_token_env,
            host_env=host_env,
        )
        if auth_err is not None:
            return auth_err
        if embedding_server is None:
            return JSONResponse({"error": "Remote embeddings are disabled."}, status_code=503)

        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload

        texts = payload.get("texts")
        is_query = payload.get("is_query", False)
        if not isinstance(is_query, bool):
            return JSONResponse({"error": "'is_query' must be a boolean."}, status_code=400)
        if not isinstance(texts, list):
            return JSONResponse({"error": "'texts' must be a list of strings."}, status_code=400)

        try:
            result = await embedding_server.embed(texts, is_query=is_query)
        except EmbeddingServerError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(result)

    async def get_admin_config_endpoint(request: Request) -> JSONResponse:
        auth_err = _require_admin_only(
            request,
            api_token_env=api_token_env,
            read_token_env=read_token_env,
            host_env=host_env,
        )
        if auth_err is not None:
            return auth_err
        if resolved_builder is None:
            return JSONResponse({"error": "Snapshot builder is not configured."}, status_code=503)
        cfg = resolved_builder.get_sanitized_config()
        cfg["embeddings"] = (
            embedding_server.status if embedding_server is not None else {"enabled": False, "ready": False}
        )
        cfg["repo_statuses"] = resolved_builder.list_repo_summaries()
        return JSONResponse(cfg)

    async def put_admin_config_endpoint(request: Request) -> JSONResponse:
        auth_err = _require_admin_only(
            request,
            api_token_env=api_token_env,
            read_token_env=read_token_env,
            host_env=host_env,
        )
        if auth_err is not None:
            return auth_err
        if resolved_builder is None:
            return JSONResponse({"error": "Snapshot builder is not configured."}, status_code=503)

        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload

        try:
            applied = resolved_builder.apply_admin_config(payload)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        if embedding_server is not None:
            await embedding_server.configure(enabled=bool(applied["enable_embeddings"]))
        if int(applied.get("poll_interval_seconds") or 0) > 0:
            resolved_builder.start_poller()

        applied["embeddings"] = (
            embedding_server.status if embedding_server is not None else {"enabled": False, "ready": False}
        )
        applied["repo_statuses"] = resolved_builder.list_repo_summaries()
        return JSONResponse(applied)

    async def github_push_webhook_endpoint(request: Request) -> JSONResponse:
        if resolved_builder is None:
            return JSONResponse({"error": "Snapshot builder is not configured."}, status_code=503)
        raw_body = await _read_bounded_bytes(request, max_bytes=max_webhook_bytes)
        if isinstance(raw_body, JSONResponse):
            return raw_body
        try:
            peek = orjson.loads(raw_body)
        except (UnicodeDecodeError, orjson.JSONDecodeError):
            return JSONResponse({"error": "Webhook body must be valid JSON."}, status_code=400)
        if not isinstance(peek, dict):
            return JSONResponse({"error": "Webhook payload must be a JSON object."}, status_code=400)
        repo_obj = peek.get("repository")
        full_name = repo_obj.get("full_name") if isinstance(repo_obj, Mapping) else None
        if not isinstance(full_name, str) or "/" not in full_name.strip("/"):
            return JSONResponse({"error": "Missing repository.full_name."}, status_code=400)

        repo = resolved_builder.find_repo_by_forge_slug("github", full_name)
        if repo is None or not repo.enabled or not repo.webhook_secret_env:
            return JSONResponse({"error": "Repository is not configured for GitHub push webhooks."}, status_code=404)

        owner, _, repo_name = repo.slug.rpartition("/")
        broker = GitHubForgeBroker(
            owner=owner,
            repo=repo_name,
            webhook_secret_env=repo.webhook_secret_env,
            host_env=host_env,
        )
        try:
            event = broker.verify_and_parse_push(headers=request.headers, raw_body=raw_body)
        except ForgeWebhookAuthError as exc:
            return JSONResponse({"error": str(exc)}, status_code=401)
        except ForgeConfigurationError as exc:
            return JSONResponse({"error": str(exc)}, status_code=503)
        except ForgeBrokerError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        if event is None:
            return JSONResponse({"status": "ignored"})
        if event.branch != repo.default_branch:
            return JSONResponse({"status": "ignored", "reason": "non_default_branch", "branch": event.branch})
        if not repo.index_enabled:
            return JSONResponse({"status": "ignored", "reason": "index_disabled"})

        try:
            status, _manifest = await resolved_builder.enqueue_rebuild(repo.repo_id, sha=event.commit_sha)
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(
            {"status": status, "repo_id": repo.repo_id, "commit_sha": event.commit_sha},
            status_code=202,
        )

    async def gitlab_push_webhook_endpoint(request: Request) -> JSONResponse:
        if resolved_builder is None:
            return JSONResponse({"error": "Snapshot builder is not configured."}, status_code=503)
        raw_body = await _read_bounded_bytes(request, max_bytes=max_webhook_bytes)
        if isinstance(raw_body, JSONResponse):
            return raw_body
        try:
            peek = orjson.loads(raw_body)
        except (UnicodeDecodeError, orjson.JSONDecodeError):
            return JSONResponse({"error": "Webhook body must be valid JSON."}, status_code=400)
        if not isinstance(peek, dict):
            return JSONResponse({"error": "Webhook payload must be a JSON object."}, status_code=400)
        project = peek.get("project")
        path_with_ns = project.get("path_with_namespace") if isinstance(project, Mapping) else None
        if not isinstance(path_with_ns, str) or "/" not in path_with_ns.strip("/"):
            return JSONResponse({"error": "Missing project.path_with_namespace."}, status_code=400)

        repo = resolved_builder.find_repo_by_forge_slug("gitlab", path_with_ns)
        if repo is None or not repo.enabled or not repo.webhook_secret_env:
            return JSONResponse({"error": "Repository is not configured for GitLab push webhooks."}, status_code=404)

        owner, _, repo_name = repo.slug.rpartition("/")
        broker = GitLabForgeBroker(
            owner=owner,
            repo=repo_name,
            webhook_secret_env=repo.webhook_secret_env,
            host_env=host_env,
        )
        try:
            event = broker.verify_and_parse_push(headers=request.headers, raw_body=raw_body)
        except ForgeWebhookAuthError as exc:
            return JSONResponse({"error": str(exc)}, status_code=401)
        except ForgeConfigurationError as exc:
            return JSONResponse({"error": str(exc)}, status_code=503)
        except ForgeBrokerError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        if event is None:
            return JSONResponse({"status": "ignored"})
        if event.branch != repo.default_branch:
            return JSONResponse({"status": "ignored", "reason": "non_default_branch", "branch": event.branch})
        if not repo.index_enabled:
            return JSONResponse({"status": "ignored", "reason": "index_disabled"})

        try:
            status, _manifest = await resolved_builder.enqueue_rebuild(repo.repo_id, sha=event.commit_sha)
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(
            {"status": status, "repo_id": repo.repo_id, "commit_sha": event.commit_sha},
            status_code=202,
        )

    async def context_endpoint(request: Request) -> JSONResponse:
        auth_err = _require_read_or_admin(
            request,
            api_token_env=api_token_env,
            read_token_env=read_token_env,
            host_env=host_env,
        )
        if auth_err is not None:
            return auth_err
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload
        files = payload.get("files", [])
        component = payload.get("component")
        components = payload.get("components", [])
        tier = payload.get("tier", "guardrails")
        repo_id = payload.get("repo_id")
        sha = payload.get("sha")
        if not isinstance(files, list) or not all(isinstance(x, str) for x in files):
            return JSONResponse({"error": "'files' must be a list of strings."}, status_code=400)
        if component is not None and not isinstance(component, str):
            return JSONResponse({"error": "'component' must be a string."}, status_code=400)
        if not isinstance(components, list) or not all(isinstance(x, str) for x in components):
            return JSONResponse({"error": "'components' must be a list of strings."}, status_code=400)
        if not isinstance(tier, str):
            return JSONResponse({"error": "'tier' must be a string."}, status_code=400)
        if repo_id is not None and (isinstance(repo_id, bool) or not isinstance(repo_id, int) or repo_id < 1):
            return JSONResponse({"error": "'repo_id' must be a positive integer."}, status_code=400)
        if sha is not None and not isinstance(sha, str):
            return JSONResponse({"error": "'sha' must be a string."}, status_code=400)
        try:
            result = await resolved_service.aget_context(
                files=files,
                component=component,
                components=components,
                tier=tier,  # type: ignore[arg-type]
                repo_id=repo_id,
                sha=sha,
            )
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(result)

    async def blast_radius_endpoint(request: Request) -> JSONResponse:
        auth_err = _require_read_or_admin(
            request,
            api_token_env=api_token_env,
            read_token_env=read_token_env,
            host_env=host_env,
        )
        if auth_err is not None:
            return auth_err
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload
        target = payload.get("target")
        depth = payload.get("depth", 2)
        min_confidence = payload.get("min_confidence", "derived")
        repo_id = payload.get("repo_id")
        sha = payload.get("sha")
        if not isinstance(target, str):
            return JSONResponse({"error": "'target' must be a string."}, status_code=400)
        if isinstance(depth, bool) or not isinstance(depth, int):
            return JSONResponse({"error": "'depth' must be an integer."}, status_code=400)
        if not isinstance(min_confidence, str):
            return JSONResponse({"error": "'min_confidence' must be a string."}, status_code=400)
        if repo_id is not None and (isinstance(repo_id, bool) or not isinstance(repo_id, int) or repo_id < 1):
            return JSONResponse({"error": "'repo_id' must be a positive integer."}, status_code=400)
        if sha is not None and not isinstance(sha, str):
            return JSONResponse({"error": "'sha' must be a string."}, status_code=400)
        try:
            result = await resolved_service.aget_blast_radius(
                target,
                depth=depth,
                min_confidence=min_confidence,  # type: ignore[arg-type]
                repo_id=repo_id,
                sha=sha,
            )
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(result)

    return Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/v1/repos", list_repos_endpoint, methods=["GET"]),
            Route("/v1/repos/{repo_id:str}/index-snapshot", get_snapshot_endpoint, methods=["GET"]),
            Route("/v1/repos/{repo_id:str}/index-snapshot/rebuild", rebuild_snapshot_endpoint, methods=["POST"]),
            Route("/v1/embed", embed_endpoint, methods=["POST"]),
            Route("/v1/admin/config", get_admin_config_endpoint, methods=["GET"]),
            Route("/v1/admin/config", put_admin_config_endpoint, methods=["PUT"]),
            Route("/webhooks/github", github_push_webhook_endpoint, methods=["POST"]),
            Route("/webhooks/gitlab", gitlab_push_webhook_endpoint, methods=["POST"]),
            Route("/v1/context", context_endpoint, methods=["POST"]),
            Route("/v1/blast-radius", blast_radius_endpoint, methods=["POST"]),
        ],
        lifespan=_lifespan,
    )


__all__ = ["DEFAULT_MAX_INDEX_BODY_BYTES", "build_index_http_app"]
