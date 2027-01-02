"""DB-free FastAPI HTTP application for svc-embed (CTR-SVC-EMBED, port 8082)."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import math
import os
import secrets
import time
from collections.abc import AsyncGenerator, Mapping
from typing import Any

import orjson
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse
from pydantic import ValidationError

from factory_core.observability import CONTENT_TYPE_PROMETHEUS, MetricsRegistry, configure_json_logging
from factory_core.storage import SnapshotStore
from factory_core.version import __version__
from svc_embed.api.schemas import EmbedRequest, EmbedResponse, HealthResponse, ReadyResponse
from svc_embed.config.settings import (
    DEFAULT_MAX_EMBED_BODY_BYTES,
    DEFAULT_MODEL_SYNC_RETRY_MAX_SECONDS,
    DEFAULT_MODEL_SYNC_RETRY_SECONDS,
    INTERNAL_TOKEN_ENV,
    SERVICE_NAME,
    EmbedBackendType,
    _parse_float_env,
    load_svc_embed_settings,
)
from svc_embed.services.model_sync import ModelSyncResult, sync_model_cache_from_store
from svc_embed.services.openai_compat import OpenAICompatEmbedBackend
from svc_embed.services.pool import (
    EmbeddingPoolError,
    EmbeddingWorkerPool,
    create_pool_from_env,
)

_logger = logging.getLogger(__name__)


class _OrjsonResponse(Response):
    """FastAPI Response subclass serializing JSON payloads directly with orjson."""

    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return orjson.dumps(content)


def _verify_internal_bearer(authorization_header: str | None, expected_token: str) -> str | None:
    """Validate Authorization: Bearer <token> against EMBED_INTERNAL_TOKEN in constant time (fail-closed)."""
    if not expected_token:
        return "Embedding service internal authentication token is not configured."
    if not authorization_header:
        return "Missing Authorization header."
    parts = authorization_header.strip().split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return "Authorization header must use 'Bearer <token>' format."
    provided = parts[1].strip()
    if not provided or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in provided):
        return "Malformed Bearer token."
    if not hmac.compare_digest(provided.encode("utf-8"), expected_token.encode("utf-8")):
        return "Invalid internal authentication token."
    return None


async def _read_bounded_bytes(request: Request, *, max_bytes: int) -> bytes | _OrjsonResponse:
    """Read an HTTP request body enforcing a strict byte limit (HTTP 413 on overflow)."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length.strip())
        except ValueError:
            return _OrjsonResponse({"error": "Invalid Content-Length header."}, status_code=400)
        if declared < 0:
            return _OrjsonResponse({"error": "Invalid Content-Length header."}, status_code=400)
        if declared > max_bytes:
            return _OrjsonResponse(
                {"error": f"Request body exceeds maximum size of {max_bytes} bytes."},
                status_code=413,
            )

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return _OrjsonResponse(
                {"error": f"Request body exceeds maximum size of {max_bytes} bytes."},
                status_code=413,
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _format_validation_error(exc: ValidationError | RequestValidationError) -> str:
    """Render a concise single-line 400 validation message from a Pydantic/FastAPI validation error."""
    errors = exc.errors()
    if not errors:
        return "Request validation failed."
    first = errors[0]
    loc_parts = [str(part) for part in first.get("loc", ()) if part != "body"]
    loc = ".".join(loc_parts)
    msg = str(first.get("msg") or "Invalid input.")
    return f"{loc}: {msg}" if loc else msg


def _compute_model_sync_status(
    *,
    enabled: bool,
    sync_result: ModelSyncResult | None,
    skip_sync: bool = False,
) -> float:
    """Map model sync state to numeric gauge value (1=healthy/disabled/skipped, 0=awaiting_seed/retry, -1=integrity_error)."""
    if not enabled or skip_sync:
        return 1.0
    if sync_result is None:
        return 0.0
    if sync_result.integrity_error:
        return -1.0
    if sync_result.awaiting_seed or not sync_result.succeeded:
        return 0.0
    return 1.0


def _compute_retry_backoff_seconds(
    base_seconds: float,
    attempt: int,
    *,
    max_seconds: float = DEFAULT_MODEL_SYNC_RETRY_MAX_SECONDS,
) -> float:
    """Compute bounded exponential backoff with equal jitter (always in [0.5 * exp_delay, exp_delay] <= cap)."""
    effective_cap = max(max_seconds, base_seconds)
    exp_delay = min(effective_cap, base_seconds * (2 ** min(max(0, attempt), 16)))
    half = exp_delay * 0.5
    jitter_fraction = secrets.randbelow(1_000_000) / 1_000_000.0
    return half + (half * jitter_fraction)


def build_svc_embed_app(
    *,
    pool: EmbeddingWorkerPool | OpenAICompatEmbedBackend | None = None,
    internal_token: str | None = None,
    host_env: Mapping[str, str] | None = None,
    metrics: MetricsRegistry | None = None,
    max_body_bytes: int = DEFAULT_MAX_EMBED_BODY_BYTES,
    model_store: SnapshotStore | None = None,
    model_s3_prefix: str | None = None,
    model_sync_retry_seconds: float | None = None,
    warm_on_startup: bool = True,
) -> FastAPI:
    """Construct the DB-free FastAPI ASGI application implementing CTR-SVC-EMBED."""
    if max_body_bytes < 1:
        raise ValueError("max_body_bytes must be >= 1.")

    env_source = os.environ if host_env is None else host_env
    if model_sync_retry_seconds is not None:
        if not math.isfinite(model_sync_retry_seconds) or model_sync_retry_seconds <= 0:
            raise ValueError("model_sync_retry_seconds must be a finite positive number.")
        resolved_retry_seconds = float(model_sync_retry_seconds)
    else:
        resolved_retry_seconds = _parse_float_env(
            env_source.get("EMBED_MODEL_SYNC_RETRY_SECONDS"),
            default=DEFAULT_MODEL_SYNC_RETRY_SECONDS,
            name="EMBED_MODEL_SYNC_RETRY_SECONDS",
        )

    registry = metrics if metrics is not None else MetricsRegistry()

    requests_total = registry.counter(
        "svc_embed_requests_total",
        "Total POST /v1/embed HTTP requests by status code.",
        labels=("status",),
    )
    request_duration = registry.histogram(
        "svc_embed_request_duration_seconds",
        "Latency of POST /v1/embed requests in seconds.",
        labels=("status",),
    )
    texts_total = registry.counter(
        "svc_embed_texts_total",
        "Total text inputs encoded by embedding mode.",
        labels=("mode",),
    )
    queue_depth_gauge = registry.gauge(
        "svc_embed_queue_depth",
        "Current number of pending embedding requests waiting for an idle worker.",
    )
    queue_rejected_total = registry.counter(
        "svc_embed_queue_rejected_total",
        "Total embedding requests rejected due to bounded pending queue overflow.",
    )
    workers_ready_gauge = registry.gauge(
        "svc_embed_workers_ready",
        "Current number of alive and ready Harrier ONNX worker subprocesses.",
    )
    workers_total_gauge = registry.gauge(
        "svc_embed_workers_total",
        "Configured total number of worker slots in the embedding worker pool.",
    )
    worker_restarts_total = registry.counter(
        "svc_embed_worker_restarts_total",
        "Total number of Harrier ONNX worker subprocess respawns after crash or timeout.",
    )
    model_sync_status_gauge = registry.gauge(
        "svc_embed_model_sync_status",
        "Model cache sync status (1=synced or disabled, 0=awaiting_seed or transient retry, -1=integrity_error).",
    )

    resolved_pool: EmbeddingWorkerPool | OpenAICompatEmbedBackend
    if pool is None:
        settings = load_svc_embed_settings(env_source)
        if settings.backend == "openai_compat":
            resolved_pool = OpenAICompatEmbedBackend.from_settings(
                settings,
                on_restart=worker_restarts_total.inc,
                on_queue_depth_change=queue_depth_gauge.set,
                on_queue_rejected=queue_rejected_total.inc,
                on_ready_workers_change=workers_ready_gauge.set,
            )
        else:
            resolved_pool = create_pool_from_env(
                env_source,
                on_restart=worker_restarts_total.inc,
                on_queue_depth_change=queue_depth_gauge.set,
                on_queue_rejected=queue_rejected_total.inc,
                on_ready_workers_change=workers_ready_gauge.set,
            )
    else:
        resolved_pool = pool
        resolved_pool.attach_callbacks(
            on_restart=worker_restarts_total.inc,
            on_queue_depth_change=queue_depth_gauge.set,
            on_queue_rejected=queue_rejected_total.inc,
            on_ready_workers_change=workers_ready_gauge.set,
        )

    backend_name: EmbedBackendType = (
        "openai_compat" if isinstance(resolved_pool, OpenAICompatEmbedBackend) else "harrier"
    )
    workers_total_gauge.set(resolved_pool.num_workers)
    workers_ready_gauge.set(resolved_pool.workers_ready)
    queue_depth_gauge.set(resolved_pool.queue_depth)
    skip_model_sync = isinstance(resolved_pool, OpenAICompatEmbedBackend)
    model_sync_status_gauge.set(
        _compute_model_sync_status(
            enabled=resolved_pool.enabled,
            sync_result=None,
            skip_sync=skip_model_sync,
        )
    )
    resolved_expected_variant = (
        None
        if skip_model_sync
        else (resolved_pool.variant or env_source.get("EIDOS_SEMANTIC_VARIANT", "").strip() or None)
    )

    def _resolve_expected_token() -> str:
        if internal_token is not None:
            return internal_token.strip()
        return env_source.get(INTERNAL_TOKEN_ENV, "").strip()

    @contextlib.asynccontextmanager
    async def _lifespan(fastapi_app: FastAPI) -> AsyncGenerator[None]:
        startup_ready_event = asyncio.Event()
        fastapi_app.state.startup_ready_event = startup_ready_event
        startup_task: asyncio.Task[None] | None = None

        if not resolved_pool.enabled or isinstance(resolved_pool, OpenAICompatEmbedBackend):
            fastapi_app.state.model_sync_result = ModelSyncResult(attempted=False, succeeded=True)
            fastapi_app.state.startup_in_progress = False
            fastapi_app.state.startup_task = None
            model_sync_status_gauge.set(1.0)
            if warm_on_startup:
                await resolved_pool.start()
            workers_ready_gauge.set(resolved_pool.workers_ready)
            startup_ready_event.set()
        else:
            fastapi_app.state.startup_in_progress = True

            async def _retry_model_sync() -> None:
                attempt = 0
                while True:
                    delay = _compute_retry_backoff_seconds(
                        resolved_retry_seconds,
                        attempt,
                        max_seconds=DEFAULT_MODEL_SYNC_RETRY_MAX_SECONDS,
                    )
                    attempt += 1
                    await asyncio.sleep(delay)
                    try:
                        retry_result = await sync_model_cache_from_store(
                            model_dir=resolved_pool.model_dir,
                            s3_prefix=model_s3_prefix,
                            store=model_store,
                            env=env_source,
                            expected_variant=resolved_expected_variant,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        _logger.warning(
                            "Unexpected error during background model sync retry (attempt %d): %s",
                            attempt,
                            exc,
                        )
                        continue

                    if retry_result.integrity_error:
                        fastapi_app.state.model_sync_result = retry_result
                        model_sync_status_gauge.set(_compute_model_sync_status(enabled=True, sync_result=retry_result))
                        _logger.error(
                            "Model integrity verification failed during background sync retry; "
                            "keeping svc-embed fail-closed."
                        )
                        return
                    if retry_result.succeeded and not retry_result.awaiting_seed:
                        fastapi_app.state.startup_in_progress = True
                        try:
                            fastapi_app.state.model_sync_result = retry_result
                            model_sync_status_gauge.set(
                                _compute_model_sync_status(enabled=True, sync_result=retry_result)
                            )
                            if warm_on_startup:
                                await resolved_pool.start()
                            workers_ready_gauge.set(resolved_pool.workers_ready)
                        finally:
                            fastapi_app.state.startup_in_progress = False
                        return

                    fastapi_app.state.model_sync_result = retry_result
                    model_sync_status_gauge.set(_compute_model_sync_status(enabled=True, sync_result=retry_result))
                    if not retry_result.awaiting_seed and not (retry_result.attempted and not retry_result.succeeded):
                        return

            async def _startup_and_retry_harrier() -> None:
                try:
                    sync_result: ModelSyncResult = await sync_model_cache_from_store(
                        model_dir=resolved_pool.model_dir,
                        s3_prefix=model_s3_prefix,
                        store=model_store,
                        env=env_source,
                        expected_variant=resolved_expected_variant,
                    )
                    fastapi_app.state.model_sync_result = sync_result
                    model_sync_status_gauge.set(_compute_model_sync_status(enabled=True, sync_result=sync_result))
                    sync_blocked = sync_result.integrity_error or sync_result.awaiting_seed
                    if warm_on_startup and not sync_blocked:
                        await resolved_pool.start()
                    workers_ready_gauge.set(resolved_pool.workers_ready)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    _logger.exception("Unexpected error during Harrier background startup: %s", exc)
                    sync_result = ModelSyncResult(
                        attempted=True,
                        succeeded=False,
                        warning=f"Unexpected model sync/startup error: {exc}",
                        manifest_verified=False,
                        integrity_error=False,
                        awaiting_seed=True,
                    )
                    fastapi_app.state.model_sync_result = sync_result
                    model_sync_status_gauge.set(_compute_model_sync_status(enabled=True, sync_result=sync_result))
                finally:
                    fastapi_app.state.startup_in_progress = False
                    startup_ready_event.set()

                should_retry = (sync_result.awaiting_seed and not sync_result.integrity_error) or (
                    sync_result.attempted
                    and not sync_result.succeeded
                    and not sync_result.integrity_error
                    and resolved_pool.workers_ready == 0
                )
                if should_retry:
                    await _retry_model_sync()

            startup_task = asyncio.create_task(_startup_and_retry_harrier())
            fastapi_app.state.startup_task = startup_task

        try:
            yield
        finally:
            try:
                if startup_task is not None:
                    if not startup_task.done():
                        startup_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await startup_task
            finally:
                fastapi_app.state.startup_task = None
                fastapi_app.state.startup_in_progress = False
                await resolved_pool.stop()
                workers_ready_gauge.set(resolved_pool.workers_ready)

    app = FastAPI(
        title="Eidos Factory Warm Embedding Service API",
        version=__version__,
        default_response_class=_OrjsonResponse,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=_lifespan,
    )
    app.state.pool = resolved_pool
    app.state.metrics = registry
    app.state.model_sync_result = None
    app.state.startup_in_progress = False
    app.state.startup_task = None
    app.state.startup_ready_event = None

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation_error(_request: Request, exc: RequestValidationError) -> _OrjsonResponse:
        return _OrjsonResponse({"error": _format_validation_error(exc)}, status_code=400)

    @app.get("/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        return HealthResponse(status="ok", service=SERVICE_NAME, version=__version__)

    @app.get("/readyz", response_model=ReadyResponse)
    async def readyz(response: Response) -> ReadyResponse:
        startup_in_progress = bool(app.state.startup_in_progress)
        sync_result: ModelSyncResult | None = app.state.model_sync_result
        sync_blocked = bool(
            resolved_pool.enabled
            and (
                startup_in_progress
                or (sync_result is not None and (sync_result.integrity_error or sync_result.awaiting_seed))
            )
        )
        if sync_blocked:
            status_info = resolved_pool.status
            workers_ready_gauge.set(0)
            queue_depth_gauge.set(status_info["queue_depth"])
            response.status_code = 503
            return ReadyResponse(
                status="not_ready",
                service=SERVICE_NAME,
                backend=backend_name,
                enabled=bool(status_info["enabled"]),
                ready=False,
                workers_ready=0,
                workers_total=int(status_info["workers_total"]),
                queue_depth=int(status_info["queue_depth"]),
                model_id=None,
                embedding_dim=None,
            )
        resolved_pool.trigger_recovery()
        status_info = resolved_pool.status
        workers_ready_gauge.set(status_info["workers_ready"])
        queue_depth_gauge.set(status_info["queue_depth"])
        is_ready = bool(status_info["ready"])
        response.status_code = 200 if is_ready else 503
        return ReadyResponse(
            status="ready" if is_ready else "not_ready",
            service=SERVICE_NAME,
            backend=backend_name,
            enabled=bool(status_info["enabled"]),
            ready=is_ready,
            workers_ready=int(status_info["workers_ready"]),
            workers_total=int(status_info["workers_total"]),
            queue_depth=int(status_info["queue_depth"]),
            model_id=status_info["model_id"],
            embedding_dim=status_info["embedding_dim"],
        )

    @app.get("/metrics", response_class=PlainTextResponse)
    async def metrics_endpoint() -> PlainTextResponse:
        workers_ready_gauge.set(resolved_pool.workers_ready)
        workers_total_gauge.set(resolved_pool.num_workers)
        queue_depth_gauge.set(resolved_pool.queue_depth)
        model_sync_status_gauge.set(
            _compute_model_sync_status(
                enabled=resolved_pool.enabled,
                sync_result=app.state.model_sync_result,
                skip_sync=skip_model_sync,
            )
        )
        return PlainTextResponse(registry.render_prometheus(), media_type=CONTENT_TYPE_PROMETHEUS)

    @app.post("/v1/embed", response_model=EmbedResponse)
    async def embed_endpoint(request: Request) -> Response:
        started = time.monotonic()

        def _finish(
            payload: dict[str, Any],
            *,
            status_code: int,
            headers: dict[str, str] | None = None,
        ) -> _OrjsonResponse:
            elapsed = max(0.0, time.monotonic() - started)
            code_str = str(status_code)
            requests_total.inc(status=code_str)
            request_duration.observe(elapsed, status=code_str)
            return _OrjsonResponse(payload, status_code=status_code, headers=headers)

        auth_error = _verify_internal_bearer(request.headers.get("authorization"), _resolve_expected_token())
        if auth_error is not None:
            return _finish({"error": auth_error}, status_code=401, headers={"WWW-Authenticate": "Bearer"})

        raw_body = await _read_bounded_bytes(request, max_bytes=max_body_bytes)
        if isinstance(raw_body, _OrjsonResponse):
            elapsed = max(0.0, time.monotonic() - started)
            code_str = str(raw_body.status_code)
            requests_total.inc(status=code_str)
            request_duration.observe(elapsed, status=code_str)
            return raw_body

        try:
            body = orjson.loads(raw_body)
        except (UnicodeDecodeError, orjson.JSONDecodeError):
            return _finish({"error": "Request body must be valid JSON."}, status_code=400)

        if not isinstance(body, dict):
            return _finish({"error": "Request body must be a JSON object."}, status_code=400)

        try:
            embed_req = EmbedRequest.model_validate(body)
        except ValidationError as exc:
            return _finish({"error": _format_validation_error(exc)}, status_code=400)

        if resolved_pool.enabled:
            if app.state.startup_in_progress:
                return _finish(
                    {"error": "Embedding service is initializing model cache and worker pool."},
                    status_code=503,
                )
            sync_result: ModelSyncResult | None = app.state.model_sync_result
            if sync_result is not None:
                if sync_result.integrity_error:
                    return _finish({"error": "Embedding model integrity verification failed."}, status_code=503)
                if sync_result.awaiting_seed:
                    return _finish(
                        {"error": "Embedding model artifacts are not yet seeded in object storage."},
                        status_code=503,
                    )

        try:
            result = await resolved_pool.embed(embed_req.texts, is_query=embed_req.is_query)
        except EmbeddingPoolError as exc:
            headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
            return _finish({"error": exc.public_message}, status_code=exc.status_code, headers=headers)

        response_model = EmbedResponse.model_validate(result)
        texts_total.inc(
            amount=float(len(response_model.embeddings_b64)), mode="query" if embed_req.is_query else "document"
        )
        return _finish(response_model.model_dump(), status_code=200)

    return app


def serve_svc_embed(*, host: str = "127.0.0.1", port: int = 8082) -> None:
    """Start the DB-free svc-embed HTTP server."""
    settings = load_svc_embed_settings()
    configure_json_logging(SERVICE_NAME, level=settings.log_level)
    app = build_svc_embed_app()
    uvicorn.run(app, host=host, port=port, access_log=False, log_config=None)


__all__ = [
    "DEFAULT_MAX_EMBED_BODY_BYTES",
    "INTERNAL_TOKEN_ENV",
    "SERVICE_NAME",
    "build_svc_embed_app",
    "serve_svc_embed",
]
