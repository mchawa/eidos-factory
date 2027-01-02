"""Model-agnostic OpenAI-compatible HTTP embedding backend for svc-embed (CMP-EMBED-POOL).

Strictly complies with POL-ZERO-LLM-SDKS: uses only ``httpx``, ``orjson``, and Python stdlib
(zero LLM SDKs, zero ``numpy`` / ONNX runtime dependencies).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import logging
import math
import os
import struct
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypedDict
from urllib.parse import quote

import httpx
import orjson

from svc_embed.config.settings import (
    DEFAULT_EMBED_WORKERS,
    DEFAULT_MAX_EMBED_BATCH_SIZE,
    DEFAULT_MAX_EMBED_TEXT_CHARS,
    DEFAULT_MAX_QUEUE_DEPTH,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    DEFAULT_UPSTREAM_API_KEY_HEADER,
    DEFAULT_UPSTREAM_ENCODING_FORMAT,
    SvcEmbedSettings,
    UpstreamEncodingFormat,
    _validate_upstream_api_key,
    _validate_upstream_api_key_header,
    _validate_upstream_encoding_format,
    _validate_upstream_model,
    _validate_upstream_url,
    load_svc_embed_settings,
)
from svc_embed.services.pool import EmbeddingPoolError, EmbeddingPoolOverloadedError

_logger = logging.getLogger(__name__)

DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES = 16 * 1024 * 1024  # 16 MiB
_MAX_ERROR_SNIPPET_BYTES = 4096
_MAX_RETRY_AFTER_SECONDS = 60


class EmbedBatchResult(TypedDict):
    """Canonical svc-embed batch embedding payload (matches EmbedResponse schema)."""

    model_id: str
    embedding_dim: int
    embeddings_b64: list[str]


def _redact_secret(text: str, secret: str) -> str:
    """Remove any occurrence of the upstream API key (raw or URL-encoded) from diagnostics."""
    if not secret or not text:
        return text
    redacted = text.replace(secret, "[REDACTED]")
    if len(secret) >= 4:
        encoded = quote(secret, safe="")
        if encoded != secret:
            redacted = redacted.replace(encoded, "[REDACTED]")
    return redacted


def _parse_retry_after(header_value: str | None) -> int:
    """Parse an upstream integer Retry-After header safely into [1, 60], defaulting to 1."""
    if not header_value:
        return 1
    cleaned = header_value.strip()
    if not cleaned.isascii() or not cleaned.isdigit():
        return 1
    parsed = int(cleaned)
    if parsed < 1:
        return 1
    return min(parsed, _MAX_RETRY_AFTER_SECONDS)


def _decode_and_normalize_vector(raw_embedding: Any, *, index: int) -> tuple[int, str]:
    """Decode a float list or base64 float32 embedding, validate finiteness, L2-normalize, and pack to b64."""
    vals: list[float] | tuple[float, ...]
    if isinstance(raw_embedding, list):
        if not raw_embedding:
            raise EmbeddingPoolError(
                f"Upstream embedding at index {index} is empty.",
                status_code=503,
                public_message="Upstream embedding service returned an empty vector.",
            )
        decoded_list: list[float] = []
        for elem in raw_embedding:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                raise EmbeddingPoolError(
                    f"Upstream embedding at index {index} contains a non-numeric element.",
                    status_code=503,
                    public_message="Upstream embedding service returned a malformed vector.",
                )
            try:
                fv = float(elem)
            except OverflowError as exc:
                raise EmbeddingPoolError(
                    f"Upstream embedding at index {index} contains an out-of-range numeric value.",
                    status_code=503,
                    public_message="Upstream embedding service returned a non-finite vector.",
                ) from exc
            if not math.isfinite(fv):
                raise EmbeddingPoolError(
                    f"Upstream embedding at index {index} contains a non-finite value.",
                    status_code=503,
                    public_message="Upstream embedding service returned a non-finite vector.",
                )
            decoded_list.append(fv)
        vals = decoded_list
    elif isinstance(raw_embedding, str):
        if not raw_embedding:
            raise EmbeddingPoolError(
                f"Upstream base64 embedding at index {index} is empty.",
                status_code=503,
                public_message="Upstream embedding service returned an empty vector.",
            )
        try:
            raw_bytes = base64.b64decode(raw_embedding.encode("ascii"), validate=True)
        except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
            raise EmbeddingPoolError(
                f"Upstream base64 embedding at index {index} is invalid base64.",
                status_code=503,
                public_message="Upstream embedding service returned invalid base64 vector data.",
            ) from exc
        if len(raw_bytes) < 4 or len(raw_bytes) % 4 != 0:
            raise EmbeddingPoolError(
                f"Upstream base64 embedding at index {index} has invalid byte length ({len(raw_bytes)}).",
                status_code=503,
                public_message="Upstream embedding service returned malformed float32 vector data.",
            )
        dim = len(raw_bytes) // 4
        vals = struct.unpack(f"<{dim}f", raw_bytes)
        for fv in vals:
            if not math.isfinite(fv):
                raise EmbeddingPoolError(
                    f"Upstream base64 embedding at index {index} contains a non-finite value.",
                    status_code=503,
                    public_message="Upstream embedding service returned a non-finite vector.",
                )
    else:
        raise EmbeddingPoolError(
            f"Upstream embedding at index {index} must be a float list or base64 string.",
            status_code=503,
            public_message="Upstream embedding service returned a malformed vector.",
        )

    dim = len(vals)
    norm = math.hypot(*vals)
    denom = norm if norm > 1e-12 else 1e-12
    normalized = [fv / denom for fv in vals]
    packed = struct.pack(f"<{dim}f", *normalized)
    return dim, base64.b64encode(packed).decode("ascii")


@dataclass
class _ConcurrencyLoopState:
    """Event-loop-bound concurrency slots and bounded FIFO waiters."""

    loop: asyncio.AbstractEventLoop
    in_flight: int
    waiters: deque[asyncio.Future[None]]


class OpenAICompatEmbedBackend:
    """Model-agnostic OpenAI-compatible HTTP ``POST /v1/embeddings`` backend with bounded concurrency & queuing."""

    backend: Literal["openai_compat"] = "openai_compat"

    def __init__(
        self,
        *,
        enabled: bool = True,
        upstream_url: str | None = None,
        upstream_model: str | None = None,
        upstream_api_key: str = "",
        upstream_api_key_header: str = DEFAULT_UPSTREAM_API_KEY_HEADER,
        upstream_dimensions: int | None = None,
        upstream_encoding_format: UpstreamEncodingFormat = DEFAULT_UPSTREAM_ENCODING_FORMAT,
        query_prefix: str = "",
        doc_prefix: str = "",
        max_concurrency: int = DEFAULT_EMBED_WORKERS,
        max_queue_depth: int = DEFAULT_MAX_QUEUE_DEPTH,
        max_batch_size: int = DEFAULT_MAX_EMBED_BATCH_SIZE,
        max_text_chars: int = DEFAULT_MAX_EMBED_TEXT_CHARS,
        request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        max_response_bytes: int = DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES,
        http_client: httpx.AsyncClient | None = None,
        on_restart: Callable[[], None] | None = None,
        on_queue_depth_change: Callable[[int], None] | None = None,
        on_queue_rejected: Callable[[], None] | None = None,
        on_ready_workers_change: Callable[[int], None] | None = None,
    ) -> None:
        if isinstance(max_concurrency, bool) or max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        if isinstance(max_queue_depth, bool) or max_queue_depth < 0:
            raise ValueError("max_queue_depth must be >= 0.")
        if isinstance(max_batch_size, bool) or max_batch_size < 1:
            raise ValueError("max_batch_size must be >= 1.")
        if isinstance(max_text_chars, bool) or max_text_chars < 1:
            raise ValueError("max_text_chars must be >= 1.")
        if not math.isfinite(request_timeout_seconds) or request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be a finite positive number.")
        if isinstance(max_response_bytes, bool) or max_response_bytes < 1:
            raise ValueError("max_response_bytes must be >= 1.")
        if upstream_dimensions is not None and (isinstance(upstream_dimensions, bool) or upstream_dimensions < 1):
            raise ValueError("upstream_dimensions must be a positive integer.")

        validated_url = _validate_upstream_url(upstream_url) if upstream_url is not None else None
        validated_model = _validate_upstream_model(upstream_model)
        validated_key = _validate_upstream_api_key(upstream_api_key)
        validated_header = _validate_upstream_api_key_header(upstream_api_key_header)
        validated_encoding = _validate_upstream_encoding_format(upstream_encoding_format)

        self.enabled = bool(enabled)
        if self.enabled:
            if not validated_url:
                raise ValueError("upstream_url is required when OpenAICompatEmbedBackend is enabled.")
            if not validated_model:
                raise ValueError("upstream_model is required when OpenAICompatEmbedBackend is enabled.")

        self._upstream_url = validated_url
        self._upstream_model = validated_model
        self._upstream_api_key = validated_key
        self.upstream_api_key_header = validated_header
        self.upstream_dimensions = int(upstream_dimensions) if upstream_dimensions is not None else None
        self.upstream_encoding_format: UpstreamEncodingFormat = validated_encoding
        self.query_prefix = query_prefix
        self.doc_prefix = doc_prefix

        self.max_concurrency = int(max_concurrency)
        self.num_workers = self.max_concurrency
        self.max_queue_depth = int(max_queue_depth)
        self.max_batch_size = int(max_batch_size)
        self.max_text_chars = int(max_text_chars)
        self.request_timeout_seconds = float(request_timeout_seconds)
        self.max_response_bytes = int(max_response_bytes)

        self._http_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._owned_loop: asyncio.AbstractEventLoop | None = None

        self._on_restart = on_restart
        self._on_queue_depth_change = on_queue_depth_change
        self._on_queue_rejected = on_queue_rejected
        self._on_ready_workers_change = on_ready_workers_change

        self._loop_state: _ConcurrencyLoopState | None = None
        self._started = False
        self._closed = False
        self._embedding_dim: int | None = self.upstream_dimensions
        self._last_error: str | None = None

    @classmethod
    def from_settings(
        cls,
        settings: SvcEmbedSettings,
        *,
        http_client: httpx.AsyncClient | None = None,
        max_response_bytes: int = DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES,
        on_restart: Callable[[], None] | None = None,
        on_queue_depth_change: Callable[[int], None] | None = None,
        on_queue_rejected: Callable[[], None] | None = None,
        on_ready_workers_change: Callable[[int], None] | None = None,
    ) -> OpenAICompatEmbedBackend:
        """Build an OpenAICompatEmbedBackend from validated SvcEmbedSettings."""
        return cls(
            enabled=settings.enabled,
            upstream_url=settings.upstream_url,
            upstream_model=settings.upstream_model,
            upstream_api_key=settings.upstream_api_key,
            upstream_api_key_header=settings.upstream_api_key_header,
            upstream_dimensions=settings.upstream_dimensions,
            upstream_encoding_format=settings.upstream_encoding_format,
            query_prefix=settings.query_prefix,
            doc_prefix=settings.doc_prefix,
            max_concurrency=settings.upstream_max_concurrency,
            max_queue_depth=settings.max_queue_depth,
            max_batch_size=settings.max_batch_size,
            max_text_chars=settings.max_text_chars,
            request_timeout_seconds=settings.request_timeout_seconds,
            max_response_bytes=max_response_bytes,
            http_client=http_client,
            on_restart=on_restart,
            on_queue_depth_change=on_queue_depth_change,
            on_queue_rejected=on_queue_rejected,
            on_ready_workers_change=on_ready_workers_change,
        )

    def __repr__(self) -> str:
        return (
            f"OpenAICompatEmbedBackend(enabled={self.enabled!r}, "
            f"upstream_model={self._upstream_model!r}, "
            f"max_concurrency={self.max_concurrency!r}, "
            f"api_key_configured={bool(self._upstream_api_key)!r})"
        )

    def attach_callbacks(
        self,
        *,
        on_restart: Callable[[], None] | None = None,
        on_queue_depth_change: Callable[[int], None] | None = None,
        on_queue_rejected: Callable[[], None] | None = None,
        on_ready_workers_change: Callable[[int], None] | None = None,
    ) -> None:
        """Attach observability callbacks without overwriting explicitly configured hooks."""
        if self._on_restart is None and on_restart is not None:
            self._on_restart = on_restart
        if self._on_queue_depth_change is None and on_queue_depth_change is not None:
            self._on_queue_depth_change = on_queue_depth_change
        if self._on_queue_rejected is None and on_queue_rejected is not None:
            self._on_queue_rejected = on_queue_rejected
        if self._on_ready_workers_change is None and on_ready_workers_change is not None:
            self._on_ready_workers_change = on_ready_workers_change

    def _ensure_loop_state(self) -> _ConcurrencyLoopState:
        loop = asyncio.get_running_loop()
        if self._loop_state is None or self._loop_state.loop is not loop:
            self._loop_state = _ConcurrencyLoopState(loop=loop, in_flight=0, waiters=deque())
        return self._loop_state

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        loop = asyncio.get_running_loop()
        if self._owned_client is None or self._owned_client.is_closed or self._owned_loop is not loop:
            self._owned_client = httpx.AsyncClient(
                follow_redirects=False,
                timeout=httpx.Timeout(self.request_timeout_seconds),
                limits=httpx.Limits(
                    max_connections=max(self.max_concurrency * 2, 10),
                    max_keepalive_connections=max(self.max_concurrency, 5),
                ),
            )
            self._owned_loop = loop
        return self._owned_client

    def _notify_queue_depth(self, depth: int) -> None:
        if self._on_queue_depth_change is not None:
            self._on_queue_depth_change(depth)

    def _notify_ready_workers(self) -> None:
        if self._on_ready_workers_change is not None:
            self._on_ready_workers_change(self.workers_ready)

    def _record_error(self, message: str) -> str:
        safe = _redact_secret(message, self._upstream_api_key)[:300]
        self._last_error = safe
        return safe

    @property
    def workers_total(self) -> int:
        return self.max_concurrency

    @property
    def workers_ready(self) -> int:
        if not self.enabled or self._closed or not self._started:
            return 0
        return self.max_concurrency

    @property
    def queue_depth(self) -> int:
        if self._loop_state is None:
            return 0
        return len(self._loop_state.waiters)

    @property
    def total_restarts(self) -> int:
        return 0

    @property
    def is_ready(self) -> bool:
        return (not self.enabled) or (self.workers_ready >= 1)

    @property
    def model_id(self) -> str | None:
        if not self.enabled:
            return None
        return self._upstream_model

    @property
    def embedding_dim(self) -> int | None:
        if not self.enabled:
            return None
        return self._embedding_dim

    @property
    def status(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "enabled": self.enabled,
            "ready": self.is_ready,
            "workers_ready": self.workers_ready,
            "workers_total": self.workers_total,
            "queue_depth": self.queue_depth,
            "model_id": self.model_id,
            "embedding_dim": self.embedding_dim,
            "worker_restarts": 0,
            "last_error": self._last_error,
        }

    def trigger_recovery(self) -> int:
        """No-op recovery hook matching EmbeddingWorkerPool's runtime interface."""
        return 0

    async def start(self) -> int:
        """Initialize the OpenAI-compatible HTTP backend and mark concurrency slots ready."""
        self._closed = False
        self._ensure_loop_state()
        if not self.enabled:
            self._started = False
            self._notify_ready_workers()
            return 0
        self._get_client()
        self._started = True
        self._notify_ready_workers()
        return self.workers_ready

    async def aclose(self) -> None:
        """Close the owned httpx AsyncClient and reject any pending queued waiters."""
        self._closed = True
        self._started = False
        if self._loop_state is not None:
            while self._loop_state.waiters:
                waiter = self._loop_state.waiters.popleft()
                if not waiter.done():
                    waiter.set_exception(
                        EmbeddingPoolError(
                            "Embedding backend is shutting down.",
                            status_code=503,
                            public_message="Embedding backend is shutting down.",
                        )
                    )
            self._notify_queue_depth(0)

        if self._owned_client is not None and not self._owned_client.is_closed:
            await self._owned_client.aclose()
        self._owned_client = None
        self._owned_loop = None
        self._notify_ready_workers()

    async def stop(self) -> None:
        """Alias for aclose()."""
        await self.aclose()

    def validate_inputs(self, texts: Sequence[str], *, is_query: bool) -> list[str]:
        """Validate texts (1..max_batch_size strings <= max_text_chars) and strict boolean is_query."""
        if not isinstance(is_query, bool):
            raise EmbeddingPoolError("'is_query' must be a boolean.", status_code=400)
        if not isinstance(texts, Sequence) or isinstance(texts, (str, bytes)) or not texts:
            raise EmbeddingPoolError("'texts' must be a non-empty list of strings.", status_code=400)
        if len(texts) > self.max_batch_size:
            raise EmbeddingPoolError(
                f"Batch size {len(texts)} exceeds maximum of {self.max_batch_size} texts.",
                status_code=400,
            )
        cleaned: list[str] = []
        for idx, item in enumerate(texts):
            if not isinstance(item, str):
                raise EmbeddingPoolError(f"'texts[{idx}]' must be a string.", status_code=400)
            if len(item) > self.max_text_chars:
                raise EmbeddingPoolError(
                    f"'texts[{idx}]' exceeds maximum length of {self.max_text_chars} characters.",
                    status_code=400,
                )
            cleaned.append(item)
        return cleaned

    def _release_slot(self, state: _ConcurrencyLoopState) -> None:
        while state.waiters:
            waiter = state.waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                self._notify_queue_depth(len(state.waiters))
                return
        state.in_flight = max(0, state.in_flight - 1)
        self._notify_queue_depth(len(state.waiters))

    async def _acquire_slot(self, state: _ConcurrencyLoopState, *, timeout_seconds: float) -> None:
        if not state.waiters and state.in_flight < self.max_concurrency:
            state.in_flight += 1
            return
        if len(state.waiters) >= self.max_queue_depth:
            if self._on_queue_rejected is not None:
                self._on_queue_rejected()
            raise EmbeddingPoolOverloadedError(
                f"Embedding pending queue reached limit ({self.max_queue_depth}).",
                public_message="Embedding worker pool is overloaded; please retry.",
                retry_after=1,
            )

        waiter: asyncio.Future[None] = state.loop.create_future()
        state.waiters.append(waiter)
        self._notify_queue_depth(len(state.waiters))
        try:
            await asyncio.wait_for(asyncio.shield(waiter), timeout=timeout_seconds)
        except TimeoutError as exc:
            if waiter.done() and not waiter.cancelled() and waiter.exception() is None:
                self._release_slot(state)
            else:
                waiter.cancel()
                with contextlib.suppress(ValueError):
                    state.waiters.remove(waiter)
                self._notify_queue_depth(len(state.waiters))
            raise EmbeddingPoolError(
                f"Timed out waiting for an available embedding slot after {self.request_timeout_seconds}s.",
                status_code=504,
                public_message="Embedding request timed out waiting for worker.",
            ) from exc
        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled() and waiter.exception() is None:
                self._release_slot(state)
            else:
                waiter.cancel()
                with contextlib.suppress(ValueError):
                    state.waiters.remove(waiter)
                self._notify_queue_depth(len(state.waiters))
            raise

    def _build_request_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        if self._upstream_api_key:
            if self.upstream_api_key_header.lower() == "authorization":
                headers[self.upstream_api_key_header] = f"Bearer {self._upstream_api_key}"
            else:
                headers[self.upstream_api_key_header] = self._upstream_api_key
        return headers

    def _build_request_body(self, texts: list[str], *, is_query: bool) -> bytes:
        prefix = self.query_prefix if is_query else self.doc_prefix
        prefixed_texts = [f"{prefix}{text}" for text in texts] if prefix else list(texts)
        payload: dict[str, Any] = {
            "model": self._upstream_model,
            "input": prefixed_texts,
        }
        if self.upstream_encoding_format != "none":
            payload["encoding_format"] = self.upstream_encoding_format
        if self.upstream_dimensions is not None:
            payload["dimensions"] = self.upstream_dimensions
        return orjson.dumps(payload)

    async def _read_bounded_response_body(self, resp: httpx.Response, *, max_bytes: int) -> bytes:
        raw_cl = resp.headers.get("content-length")
        content_encoding = (resp.headers.get("content-encoding") or "").strip().lower()
        if raw_cl is not None and content_encoding in ("", "identity"):
            cleaned_cl = raw_cl.strip()
            if cleaned_cl.isascii() and cleaned_cl.isdigit() and int(cleaned_cl) > max_bytes:
                msg = self._record_error(
                    f"Upstream embedding response Content-Length ({cleaned_cl}) exceeds cap ({max_bytes} bytes)."
                )
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding response exceeded maximum size.",
                )

        chunks: list[bytes] = []
        total = 0
        async for chunk in resp.aiter_bytes():
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                msg = self._record_error(f"Upstream embedding response exceeded maximum size ({max_bytes} bytes).")
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding response exceeded maximum size.",
                )
            chunks.append(chunk)
        return b"".join(chunks)

    async def _read_error_snippet(self, resp: httpx.Response) -> str:
        chunks: list[bytes] = []
        total = 0
        async for chunk in resp.aiter_bytes():
            if not chunk:
                continue
            remaining = _MAX_ERROR_SNIPPET_BYTES - total
            if remaining <= 0:
                break
            chunks.append(chunk[:remaining])
            total += min(len(chunk), remaining)
            if total >= _MAX_ERROR_SNIPPET_BYTES:
                break
        raw_text = b"".join(chunks).decode("utf-8", errors="replace").strip()
        return _redact_secret(raw_text, self._upstream_api_key)[:256]

    def _parse_response_payload(self, raw_bytes: bytes, *, expected_count: int) -> EmbedBatchResult:
        try:
            payload = orjson.loads(raw_bytes)
        except (UnicodeDecodeError, orjson.JSONDecodeError) as exc:
            msg = self._record_error("Upstream embedding service returned invalid JSON.")
            raise EmbeddingPoolError(
                msg,
                status_code=503,
                public_message="Upstream embedding service returned invalid JSON.",
            ) from exc

        if not isinstance(payload, dict):
            msg = self._record_error("Upstream embedding service response must be a JSON object.")
            raise EmbeddingPoolError(
                msg,
                status_code=503,
                public_message="Upstream embedding service returned a malformed payload.",
            )

        data = payload.get("data")
        if not isinstance(data, list) or len(data) != expected_count:
            msg = self._record_error(
                f"Upstream embedding service returned unexpected data count "
                f"(expected {expected_count}, got {len(data) if isinstance(data, list) else type(data).__name__})."
            )
            raise EmbeddingPoolError(
                msg,
                status_code=503,
                public_message="Upstream embedding service returned an unexpected vector count.",
            )

        ordered_entries: list[dict[str, Any] | None] = [None] * expected_count
        for entry in data:
            if not isinstance(entry, dict):
                msg = self._record_error("Upstream embedding response data item must be an object.")
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding service returned a malformed payload.",
                )
            raw_index = entry.get("index")
            if isinstance(raw_index, bool) or not isinstance(raw_index, int):
                msg = self._record_error("Upstream embedding response item missing valid integer 'index'.")
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding service returned invalid embedding indices.",
                )
            if not (0 <= raw_index < expected_count):
                msg = self._record_error(f"Upstream embedding response index {raw_index} out of range.")
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding service returned invalid embedding indices.",
                )
            if ordered_entries[raw_index] is not None:
                msg = self._record_error(f"Upstream embedding response contained duplicate index {raw_index}.")
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding service returned duplicate embedding indices.",
                )
            ordered_entries[raw_index] = entry

        embeddings_b64: list[str] = []
        batch_dim: int | None = None
        for idx, entry in enumerate(ordered_entries):
            if entry is None:
                msg = self._record_error(f"Upstream embedding response missing index {idx}.")
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding service returned incomplete embedding indices.",
                )
            try:
                vec_dim, vec_b64 = _decode_and_normalize_vector(entry.get("embedding"), index=idx)
            except EmbeddingPoolError as exc:
                self._record_error(str(exc))
                raise

            if batch_dim is None:
                batch_dim = vec_dim
            elif vec_dim != batch_dim:
                msg = self._record_error(
                    f"Upstream embedding response contained inconsistent dimensions ({batch_dim} vs {vec_dim})."
                )
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding service returned inconsistent vector dimensions.",
                )
            embeddings_b64.append(vec_b64)

        if batch_dim is None or batch_dim < 1:
            msg = self._record_error("Upstream embedding response returned zero-dimension vectors.")
            raise EmbeddingPoolError(
                msg,
                status_code=503,
                public_message="Upstream embedding service returned invalid vector dimensions.",
            )

        if self.upstream_dimensions is not None and batch_dim != self.upstream_dimensions:
            msg = self._record_error(
                f"Upstream returned embedding_dim={batch_dim}, expected configured "
                f"upstream_dimensions={self.upstream_dimensions}."
            )
            raise EmbeddingPoolError(
                msg,
                status_code=503,
                public_message="Upstream embedding service returned unexpected vector dimensions.",
            )

        if self._embedding_dim is not None and batch_dim != self._embedding_dim:
            msg = self._record_error(
                f"Upstream returned embedding_dim={batch_dim}, expected latched embedding_dim={self._embedding_dim}."
            )
            raise EmbeddingPoolError(
                msg,
                status_code=503,
                public_message="Upstream embedding service returned inconsistent vector dimensions.",
            )

        if self._embedding_dim is None:
            self._embedding_dim = batch_dim

        self._last_error = None
        return {
            "model_id": self._upstream_model or "",
            "embedding_dim": batch_dim,
            "embeddings_b64": embeddings_b64,
        }

    async def embed(self, texts: Sequence[str], *, is_query: bool = False) -> EmbedBatchResult:
        """Encode texts via the OpenAI-compatible upstream with bounded concurrency, backpressure, and validation."""
        cleaned = self.validate_inputs(texts, is_query=is_query)
        if not self.enabled:
            raise EmbeddingPoolError(
                "Remote embeddings are disabled on this svc-embed instance.",
                status_code=503,
                public_message="Remote embeddings are disabled.",
            )
        if self._closed:
            raise EmbeddingPoolError(
                "Embedding backend is shutting down.",
                status_code=503,
                public_message="Embedding backend is shutting down.",
            )
        if not self._upstream_url or not self._upstream_model:
            raise EmbeddingPoolError(
                "OpenAI-compatible embedding backend is missing upstream URL or model configuration.",
                status_code=503,
                public_message="Embedding backend is not configured.",
            )

        state = self._ensure_loop_state()
        if not self._started:
            self._started = True
            self._notify_ready_workers()

        deadline = time.monotonic() + self.request_timeout_seconds
        await self._acquire_slot(state, timeout_seconds=self.request_timeout_seconds)
        try:
            if not self.enabled or self._closed:
                raise EmbeddingPoolError(
                    "Embedding backend is unavailable.",
                    status_code=503,
                    public_message="Embedding backend is unavailable.",
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                msg = self._record_error(f"Embedding request timed out after {self.request_timeout_seconds}s.")
                raise EmbeddingPoolError(
                    msg,
                    status_code=504,
                    public_message="Embedding request timed out.",
                )

            headers = self._build_request_headers()
            request_body = self._build_request_body(cleaned, is_query=is_query)
            client = self._get_client()

            try:
                async with (
                    asyncio.timeout(remaining),
                    client.stream(
                        "POST",
                        self._upstream_url,
                        headers=headers,
                        content=request_body,
                        timeout=remaining,
                        follow_redirects=False,
                    ) as resp,
                ):
                    status_code = resp.status_code
                    if 300 <= status_code < 400:
                        msg = self._record_error(
                            f"Upstream embedding service returned disallowed redirect HTTP {status_code}."
                        )
                        _logger.warning("%s", msg)
                        raise EmbeddingPoolError(
                            msg,
                            status_code=503,
                            public_message="Upstream embedding service attempted an unsupported redirect.",
                        )

                    if status_code == 200:
                        raw_bytes = await self._read_bounded_response_body(resp, max_bytes=self.max_response_bytes)
                    else:
                        snippet = await self._read_error_snippet(resp)
                        detail = f" ({snippet})" if snippet else ""
                        msg = self._record_error(f"Upstream embedding service returned HTTP {status_code}{detail}.")
                        _logger.warning("%s", msg)
                        if status_code in (429, 503):
                            retry_after = _parse_retry_after(resp.headers.get("retry-after"))
                            raise EmbeddingPoolOverloadedError(
                                msg,
                                public_message="Upstream embedding service is overloaded or rate-limited; please retry.",
                                retry_after=retry_after,
                            )
                        if status_code == 504:
                            raise EmbeddingPoolError(
                                msg,
                                status_code=504,
                                public_message="Upstream embedding service timed out.",
                            )
                        if status_code in (401, 403):
                            raise EmbeddingPoolError(
                                msg,
                                status_code=503,
                                public_message="Upstream embedding service authentication failed.",
                            )
                        if 400 <= status_code < 500:
                            raise EmbeddingPoolError(
                                msg,
                                status_code=503,
                                public_message="Upstream embedding service rejected the request.",
                            )
                        raise EmbeddingPoolError(
                            msg,
                            status_code=503,
                            public_message="Upstream embedding service unavailable.",
                        )
            except EmbeddingPoolError:
                raise
            except (TimeoutError, httpx.TimeoutException) as exc:
                msg = self._record_error(
                    f"Upstream embedding request timed out after {self.request_timeout_seconds}s: {exc}"
                )
                _logger.warning("%s", msg)
                raise EmbeddingPoolError(
                    msg,
                    status_code=504,
                    public_message="Upstream embedding request timed out.",
                ) from exc
            except httpx.HTTPError as exc:
                msg = self._record_error(f"Upstream embedding network error: {exc}")
                _logger.warning("%s", msg)
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Upstream embedding service unavailable.",
                ) from exc
            except RuntimeError as exc:
                if self._closed:
                    raise EmbeddingPoolError(
                        "Embedding backend is shutting down.",
                        status_code=503,
                        public_message="Embedding backend is shutting down.",
                    ) from exc
                raise

            return self._parse_response_payload(raw_bytes, expected_count=len(cleaned))
        finally:
            self._release_slot(state)


def create_openai_compat_backend_from_env(
    env: Mapping[str, str] | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
    max_response_bytes: int = DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES,
    on_restart: Callable[[], None] | None = None,
    on_queue_depth_change: Callable[[int], None] | None = None,
    on_queue_rejected: Callable[[], None] | None = None,
    on_ready_workers_change: Callable[[int], None] | None = None,
) -> OpenAICompatEmbedBackend:
    """Construct an OpenAICompatEmbedBackend from canonical svc-embed environment variables."""
    source = os.environ if env is None else env
    settings = load_svc_embed_settings(source)
    return OpenAICompatEmbedBackend.from_settings(
        settings,
        http_client=http_client,
        max_response_bytes=max_response_bytes,
        on_restart=on_restart,
        on_queue_depth_change=on_queue_depth_change,
        on_queue_rejected=on_queue_rejected,
        on_ready_workers_change=on_ready_workers_change,
    )


__all__ = [
    "DEFAULT_UPSTREAM_MAX_RESPONSE_BYTES",
    "EmbedBatchResult",
    "OpenAICompatEmbedBackend",
    "create_openai_compat_backend_from_env",
]
