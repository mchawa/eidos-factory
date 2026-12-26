"""Read-only Starlette ASGI HTTP layer exposing /healthz, /v1/context, and /v1/blast-radius."""

from __future__ import annotations

import hmac
import os
from collections.abc import Mapping
from typing import Any

import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from factory_core.contracts.index import IndexServiceError
from index_service.services.service import ReadOnlyIndexService

DEFAULT_MAX_INDEX_BODY_BYTES = 256 * 1024


def _check_bearer_auth(request: Request, *, token_env: str, host_env: Mapping[str, str] | None) -> bool:
    source = os.environ if host_env is None else host_env
    expected = source.get(token_env, "").strip()
    if not expected:
        return False
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return False
    supplied = auth[7:].strip()
    if not supplied:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


async def _read_bounded_json(request: Request, *, max_bytes: int) -> dict[str, Any] | JSONResponse:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return JSONResponse({"error": "Request body exceeds maximum size."}, status_code=413)
        chunks.append(chunk)
    try:
        payload = orjson.loads(b"".join(chunks))
    except (UnicodeDecodeError, orjson.JSONDecodeError):
        return JSONResponse({"error": "Request body must be valid JSON."}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": "Request body must be a JSON object."}, status_code=400)
    return payload


def build_index_http_app(
    service: ReadOnlyIndexService,
    *,
    api_token_env: str = "FACTORY_API_TOKEN",
    max_body_bytes: int = DEFAULT_MAX_INDEX_BODY_BYTES,
    host_env: Mapping[str, str] | None = None,
) -> Starlette:
    """Create the read-only ASGI HTTP server exposing /healthz, /v1/context, and /v1/blast-radius."""
    if max_body_bytes < 1:
        raise ValueError("max_body_bytes must be >= 1.")

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "eidos-factory-index"})

    async def context_endpoint(request: Request) -> JSONResponse:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload
        files = payload.get("files", [])
        component = payload.get("component")
        components = payload.get("components", [])
        tier = payload.get("tier", "guardrails")
        if not isinstance(files, list) or not all(isinstance(x, str) for x in files):
            return JSONResponse({"error": "'files' must be a list of strings."}, status_code=400)
        if component is not None and not isinstance(component, str):
            return JSONResponse({"error": "'component' must be a string."}, status_code=400)
        if not isinstance(components, list) or not all(isinstance(x, str) for x in components):
            return JSONResponse({"error": "'components' must be a list of strings."}, status_code=400)
        if not isinstance(tier, str):
            return JSONResponse({"error": "'tier' must be a string."}, status_code=400)
        try:
            result = await service.aget_context(
                files=files,
                component=component,
                components=components,
                tier=tier,  # type: ignore[arg-type]
            )
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(result)

    async def blast_radius_endpoint(request: Request) -> JSONResponse:
        if not _check_bearer_auth(request, token_env=api_token_env, host_env=host_env):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        payload = await _read_bounded_json(request, max_bytes=max_body_bytes)
        if isinstance(payload, JSONResponse):
            return payload
        target = payload.get("target")
        depth = payload.get("depth", 2)
        min_confidence = payload.get("min_confidence", "derived")
        if not isinstance(target, str):
            return JSONResponse({"error": "'target' must be a string."}, status_code=400)
        if isinstance(depth, bool) or not isinstance(depth, int):
            return JSONResponse({"error": "'depth' must be an integer."}, status_code=400)
        if not isinstance(min_confidence, str):
            return JSONResponse({"error": "'min_confidence' must be a string."}, status_code=400)
        try:
            result = await service.aget_blast_radius(
                target,
                depth=depth,
                min_confidence=min_confidence,  # type: ignore[arg-type]
            )
        except IndexServiceError as exc:
            return JSONResponse({"error": exc.public_message}, status_code=exc.status_code)
        return JSONResponse(result)

    return Starlette(
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/v1/context", context_endpoint, methods=["POST"]),
            Route("/v1/blast-radius", blast_radius_endpoint, methods=["POST"]),
        ]
    )


__all__ = ["DEFAULT_MAX_INDEX_BODY_BYTES", "build_index_http_app"]
