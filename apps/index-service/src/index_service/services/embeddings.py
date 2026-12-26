"""Warm Harrier ONNX embedding server backed by an isolated /opt/eidos stdio JSON-lines worker."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import orjson

_logger = logging.getLogger(__name__)

DEFAULT_MAX_EMBED_BATCH_SIZE = 16
DEFAULT_MAX_EMBED_TEXT_CHARS = 16_384
DEFAULT_EMBED_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_CONCURRENT_EMBEDS = 4
_SUBPROCESS_STREAM_LIMIT_BYTES = 4 * 1024 * 1024
_MAX_STDERR_BUFFER_BYTES = 4096
_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")


class EmbeddingServerError(RuntimeError):
    """Raised when embedding validation fails (400) or the warm worker is unavailable (503/504)."""

    def __init__(self, message: str, *, status_code: int = 503, public_message: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.public_message = public_message or message


def _minimal_embed_env(*, model_dir: Path | None = None) -> dict[str, str]:
    """Strip control tokens, forge secrets, and DB DSNs from the isolated embed-worker subprocess."""
    env = {key: os.environ[key] for key in _ALLOWLISTED_ENV_KEYS if key in os.environ}
    if model_dir is not None:
        env["EIDOS_SEMANTIC_MODEL_DIR"] = str(model_dir)
    return env


class EmbeddingServer:
    """Manages one shared persistent stdio JSON-lines `eidos index embed-worker` subprocess."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        eidos_binary: str = "eidos",
        model_dir: str | Path | None = None,
        variant: str | None = None,
        max_batch_size: int = DEFAULT_MAX_EMBED_BATCH_SIZE,
        max_text_chars: int = DEFAULT_MAX_EMBED_TEXT_CHARS,
        timeout_seconds: float = DEFAULT_EMBED_TIMEOUT_SECONDS,
        max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_EMBEDS,
        worker_argv: Sequence[str] | None = None,
    ) -> None:
        if max_batch_size < 1:
            raise ValueError("max_batch_size must be >= 1.")
        if max_text_chars < 1:
            raise ValueError("max_text_chars must be >= 1.")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0.")
        if max_concurrent_requests < 1:
            raise ValueError("max_concurrent_requests must be >= 1.")

        self.enabled = bool(enabled)
        self.eidos_binary = eidos_binary
        self.model_dir = Path(model_dir).resolve() if model_dir is not None else None
        self.variant = variant
        self.max_batch_size = int(max_batch_size)
        self.max_text_chars = int(max_text_chars)
        self.timeout_seconds = float(timeout_seconds)
        self.max_concurrent_requests = int(max_concurrent_requests)
        self._worker_argv = list(worker_argv) if worker_argv is not None else None

        self._proc: asyncio.subprocess.Process | None = None
        self._model_id: str | None = None
        self._embedding_dim: int | None = None
        self._last_error: str | None = None
        self._pipe_lock: asyncio.Lock | None = None
        self._pipe_lock_loop: asyncio.AbstractEventLoop | None = None
        self._semaphore: asyncio.Semaphore | None = None
        self._semaphore_loop: asyncio.AbstractEventLoop | None = None
        self._stderr_chunks: deque[bytes] = deque()
        self._stderr_bytes: int = 0
        self._stderr_task: asyncio.Task[None] | None = None

    @property
    def is_ready(self) -> bool:
        return bool(self.enabled and self._proc is not None and self._proc.returncode is None and self._model_id)

    @property
    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "ready": self.is_ready,
            "model_id": self._model_id,
            "embedding_dim": self._embedding_dim,
            "model_dir": str(self.model_dir) if self.model_dir is not None else None,
            "last_error": self._last_error,
        }

    def _get_locks(self) -> tuple[asyncio.Semaphore, asyncio.Lock]:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not loop:
            self._semaphore = asyncio.Semaphore(self.max_concurrent_requests)
            self._semaphore_loop = loop
        if self._pipe_lock is None or self._pipe_lock_loop is not loop:
            self._pipe_lock = asyncio.Lock()
            self._pipe_lock_loop = loop
        return self._semaphore, self._pipe_lock

    def _build_worker_argv(self) -> list[str]:
        if self._worker_argv is not None:
            return list(self._worker_argv)
        argv = [self.eidos_binary, "index", "embed-worker"]
        if self.model_dir is not None:
            argv.extend(["--model-dir", str(self.model_dir)])
        if self.variant:
            argv.extend(["--variant", self.variant])
        return argv

    def _start_stderr_drain(self, stream: asyncio.StreamReader | None) -> None:
        self._stderr_chunks.clear()
        self._stderr_bytes = 0
        if stream is None:
            self._stderr_task = None
            return

        async def _drain() -> None:
            try:
                while True:
                    chunk = await stream.read(1024)
                    if not chunk:
                        break
                    if len(chunk) >= _MAX_STDERR_BUFFER_BYTES:
                        self._stderr_chunks.clear()
                        self._stderr_chunks.append(chunk[-_MAX_STDERR_BUFFER_BYTES:])
                        self._stderr_bytes = _MAX_STDERR_BUFFER_BYTES
                        continue
                    self._stderr_chunks.append(chunk)
                    self._stderr_bytes += len(chunk)
                    while self._stderr_bytes > _MAX_STDERR_BUFFER_BYTES and self._stderr_chunks:
                        overflow = self._stderr_bytes - _MAX_STDERR_BUFFER_BYTES
                        head = self._stderr_chunks[0]
                        if len(head) <= overflow:
                            self._stderr_chunks.popleft()
                            self._stderr_bytes -= len(head)
                        else:
                            self._stderr_chunks[0] = head[overflow:]
                            self._stderr_bytes -= overflow
            except (asyncio.CancelledError, OSError):
                pass

        self._stderr_task = asyncio.create_task(_drain())

    def _get_stderr_tail(self) -> str:
        return b"".join(self._stderr_chunks).decode("utf-8", errors="replace")

    async def _terminate_proc(self) -> None:
        proc = self._proc
        stderr_task = self._stderr_task
        self._proc = None
        self._stderr_task = None
        self._model_id = None
        self._embedding_dim = None
        if proc is not None and proc.returncode is None:
            try:
                if proc.stdin is not None and not proc.stdin.is_closing():
                    proc.stdin.write(orjson.dumps({"id": "shutdown", "op": "shutdown"}) + b"\n")
                    await asyncio.wait_for(proc.stdin.drain(), timeout=1.0)
                    proc.stdin.close()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
        if stderr_task is not None:
            if not stderr_task.done():
                stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stderr_task

    async def _ensure_worker_started_locked(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc

        await self._terminate_proc()
        argv = self._build_worker_argv()
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                env=_minimal_embed_env(model_dir=self.model_dir),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_SUBPROCESS_STREAM_LIMIT_BYTES,
            )
        except OSError as exc:
            self._last_error = f"Failed to start embed worker: {exc}"
            raise EmbeddingServerError(
                self._last_error,
                status_code=503,
                public_message="Embedding worker unavailable.",
            ) from exc

        self._start_stderr_drain(proc.stderr)
        assert proc.stdout is not None
        try:
            ready_line = await asyncio.wait_for(proc.stdout.readline(), timeout=self.timeout_seconds)
        except TimeoutError as exc:
            self._proc = proc
            await self._terminate_proc()
            self._last_error = "Embedding worker timed out during startup."
            raise EmbeddingServerError(
                self._last_error,
                status_code=503,
                public_message="Embedding worker startup timed out.",
            ) from exc
        except ValueError as exc:
            self._proc = proc
            await self._terminate_proc()
            self._last_error = "Embedding worker handshake exceeded stream limit."
            raise EmbeddingServerError(
                self._last_error,
                status_code=503,
                public_message="Embedding worker handshake failed.",
            ) from exc

        if not ready_line:
            if self._stderr_task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(self._stderr_task), timeout=0.5)
            stderr_tail = self._get_stderr_tail()
            self._proc = proc
            await self._terminate_proc()
            self._last_error = f"Embedding worker exited before ready: {stderr_tail.strip()[:200]}"
            raise EmbeddingServerError(
                self._last_error,
                status_code=503,
                public_message="Embedding weights or runtime unavailable.",
            )

        try:
            ready_payload = orjson.loads(ready_line)
        except orjson.JSONDecodeError as exc:
            self._proc = proc
            await self._terminate_proc()
            self._last_error = "Embedding worker emitted invalid JSON handshake."
            raise EmbeddingServerError(
                self._last_error,
                status_code=503,
                public_message="Embedding worker handshake failed.",
            ) from exc

        if not isinstance(ready_payload, dict) or not ready_payload.get("ready"):
            err_msg = (
                str(ready_payload.get("error") or "Embedding worker not ready.")
                if isinstance(ready_payload, dict)
                else "Embedding worker not ready."
            )
            self._proc = proc
            await self._terminate_proc()
            self._last_error = err_msg[:300]
            raise EmbeddingServerError(
                self._last_error,
                status_code=503,
                public_message="Embedding weights or runtime unavailable.",
            )

        self._proc = proc
        self._model_id = str(ready_payload.get("model_id") or "harrier-onnx")
        raw_dim = ready_payload.get("embedding_dim")
        self._embedding_dim = int(raw_dim) if isinstance(raw_dim, int) and not isinstance(raw_dim, bool) else 1024
        self._last_error = None
        return proc

    def validate_inputs(self, texts: Sequence[str], *, is_query: bool) -> list[str]:
        if isinstance(is_query, bool) is False:
            raise EmbeddingServerError("'is_query' must be a boolean.", status_code=400)
        if not isinstance(texts, Sequence) or isinstance(texts, (str, bytes)) or not texts:
            raise EmbeddingServerError("'texts' must be a non-empty list of strings.", status_code=400)
        if len(texts) > self.max_batch_size:
            raise EmbeddingServerError(
                f"Batch size {len(texts)} exceeds maximum of {self.max_batch_size} texts.",
                status_code=400,
            )
        cleaned: list[str] = []
        for idx, item in enumerate(texts):
            if not isinstance(item, str):
                raise EmbeddingServerError(f"'texts[{idx}]' must be a string.", status_code=400)
            if len(item) > self.max_text_chars:
                raise EmbeddingServerError(
                    f"'texts[{idx}]' exceeds maximum length of {self.max_text_chars} characters.",
                    status_code=400,
                )
            cleaned.append(item)
        return cleaned

    async def embed(self, texts: Sequence[str], *, is_query: bool = False) -> dict[str, Any]:
        """Encode ``texts`` with Harrier ONNX via the persistent worker, retrying once on worker crash."""
        cleaned = self.validate_inputs(texts, is_query=is_query)
        if not self.enabled:
            raise EmbeddingServerError(
                "Remote embeddings are disabled on this index-service instance.",
                status_code=503,
                public_message="Remote embeddings are disabled.",
            )

        sem, pipe_lock = self._get_locks()
        async with sem, pipe_lock:
            last_exc: EmbeddingServerError | None = None
            for attempt in range(2):
                if not self.enabled:
                    raise EmbeddingServerError(
                        "Remote embeddings are disabled on this index-service instance.",
                        status_code=503,
                        public_message="Remote embeddings are disabled.",
                    )
                proc = await self._ensure_worker_started_locked()
                assert proc.stdin is not None and proc.stdout is not None
                req_id = secrets.token_hex(8)
                req_line = (
                    orjson.dumps({"id": req_id, "op": "embed", "texts": cleaned, "is_query": bool(is_query)}) + b"\n"
                )
                try:
                    proc.stdin.write(req_line)
                    await asyncio.wait_for(proc.stdin.drain(), timeout=self.timeout_seconds)
                    resp_line = await asyncio.wait_for(proc.stdout.readline(), timeout=self.timeout_seconds)
                except TimeoutError as exc:
                    await self._terminate_proc()
                    self._last_error = f"Embedding request timed out after {self.timeout_seconds}s."
                    raise EmbeddingServerError(
                        self._last_error,
                        status_code=504,
                        public_message="Embedding request timed out.",
                    ) from exc
                except ValueError as exc:
                    await self._terminate_proc()
                    self._last_error = "Embedding worker response exceeded stream limit."
                    raise EmbeddingServerError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding worker response exceeded maximum size.",
                    ) from exc
                except (OSError, BrokenPipeError, ConnectionResetError) as exc:
                    await self._terminate_proc()
                    last_exc = EmbeddingServerError(
                        f"Embedding worker pipe broken: {exc}",
                        status_code=503,
                        public_message="Embedding worker crashed; please retry.",
                    )
                    self._last_error = str(last_exc)
                    if attempt == 0:
                        continue
                    raise last_exc from exc

                if not resp_line:
                    await self._terminate_proc()
                    last_exc = EmbeddingServerError(
                        "Embedding worker closed stdout unexpectedly.",
                        status_code=503,
                        public_message="Embedding worker unavailable.",
                    )
                    self._last_error = str(last_exc)
                    if attempt == 0:
                        continue
                    raise last_exc

                try:
                    resp = orjson.loads(resp_line)
                except orjson.JSONDecodeError as exc:
                    await self._terminate_proc()
                    self._last_error = "Embedding worker returned invalid JSON."
                    raise EmbeddingServerError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding worker returned invalid JSON.",
                    ) from exc

                if not isinstance(resp, dict) or resp.get("id") != req_id:
                    await self._terminate_proc()
                    self._last_error = "Embedding worker framing mismatch."
                    raise EmbeddingServerError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding worker framing error.",
                    )

                if resp.get("error"):
                    self._last_error = str(resp["error"])[:300]
                    raise EmbeddingServerError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding computation failed.",
                    )

                embeddings_b64 = resp.get("embeddings_b64")
                if not isinstance(embeddings_b64, list) or len(embeddings_b64) != len(cleaned):
                    self._last_error = "Embedding worker returned unexpected vector count."
                    raise EmbeddingServerError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding worker returned unexpected output.",
                    )

                return {
                    "model_id": str(resp.get("model_id") or self._model_id or "harrier-onnx"),
                    "embedding_dim": int(resp.get("embedding_dim") or self._embedding_dim or 1024),
                    "embeddings_b64": embeddings_b64,
                }

            assert last_exc is not None
            raise last_exc

    async def configure(self, *, enabled: bool, model_dir: str | Path | None = None) -> None:
        """Dynamically toggle embeddings or update model_dir (restarting worker if needed)."""
        _, pipe_lock = self._get_locks()
        async with pipe_lock:
            resolved_dir = Path(model_dir).resolve() if model_dir is not None else self.model_dir
            changed = (bool(enabled) != self.enabled) or (resolved_dir != self.model_dir)
            self.enabled = bool(enabled)
            self.model_dir = resolved_dir
            if changed:
                await self._terminate_proc()

    async def aclose(self) -> None:
        """Cleanly shut down the persistent embedding worker subprocess."""
        if self._pipe_lock is not None and self._pipe_lock_loop is asyncio.get_running_loop():
            async with self._pipe_lock:
                await self._terminate_proc()
        else:
            await self._terminate_proc()


__all__ = [
    "DEFAULT_EMBED_TIMEOUT_SECONDS",
    "DEFAULT_MAX_CONCURRENT_EMBEDS",
    "DEFAULT_MAX_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_EMBED_TEXT_CHARS",
    "EmbeddingServer",
    "EmbeddingServerError",
]
