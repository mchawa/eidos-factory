"""Warm Harrier ONNX embedding worker pool backed by direct ``svc_embed.services.harrier`` subprocesses."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import secrets
import sys
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

from svc_embed.config.settings import (
    DEFAULT_EMBED_WORKERS,
    DEFAULT_MAX_EMBED_BATCH_SIZE,
    DEFAULT_MAX_EMBED_TEXT_CHARS,
    DEFAULT_MAX_QUEUE_DEPTH,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    DEFAULT_STARTUP_TIMEOUT_SECONDS,
    load_svc_embed_settings,
)
from svc_embed.services.harrier import resolve_onnx_intra_op_threads

_logger = logging.getLogger(__name__)

_SUBPROCESS_STREAM_LIMIT_BYTES = 4 * 1024 * 1024  # 4 MiB per MEM-CATCH-ZSTDERROR-EXPLICITLY-AND-RAISE-D55D
_MAX_STDERR_BUFFER_BYTES = 4096
_ALLOWLISTED_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")


class EmbeddingPoolError(RuntimeError):
    """Raised when embedding validation fails (400) or the warm worker pool is unavailable (503/504)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 503,
        public_message: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.public_message = public_message or message
        self.retry_after = retry_after


class EmbeddingPoolOverloadedError(EmbeddingPoolError):
    """Raised immediately (HTTP 503 + Retry-After: 1) when the bounded pending queue is full."""

    def __init__(
        self,
        message: str = "Embedding worker pool queue is full.",
        *,
        public_message: str = "Embedding worker pool is overloaded; please retry.",
        retry_after: int = 1,
    ) -> None:
        super().__init__(message, status_code=503, public_message=public_message, retry_after=retry_after)


def _minimal_embed_env(
    *,
    model_dir: Path | None = None,
    variant: str | None = None,
    host_env: Mapping[str, str] | None = None,
    num_workers: int = DEFAULT_EMBED_WORKERS,
    onnx_intra_op_threads: int | None = None,
) -> dict[str, str]:
    """Build a minimal allowlisted subprocess environment stripping secrets and capping ONNX/BLAS/Rayon threads."""
    source = os.environ if host_env is None else host_env
    env = {key: source[key] for key in _ALLOWLISTED_ENV_KEYS if key in source}
    offline_flag = source.get("HF_HUB_OFFLINE", "").strip()
    if offline_flag in ("0", "1"):
        env["HF_HUB_OFFLINE"] = offline_flag
    if model_dir is not None:
        env["EIDOS_SEMANTIC_MODEL_DIR"] = str(model_dir)
    if variant:
        env["EIDOS_SEMANTIC_VARIANT"] = variant
    threads = resolve_onnx_intra_op_threads(
        explicit_threads=onnx_intra_op_threads,
        num_workers=num_workers,
        env=source,
    )
    threads_str = str(threads)
    env["EMBED_ONNX_INTRA_OP_THREADS"] = threads_str
    env["OMP_NUM_THREADS"] = threads_str
    env["OPENBLAS_NUM_THREADS"] = threads_str
    env["MKL_NUM_THREADS"] = threads_str
    env["TOKENIZERS_PARALLELISM"] = "false"
    return env


@dataclass
class _WorkerSlot:
    """State for one persistent stdio JSON-lines Harrier ONNX worker subprocess."""

    slot_id: int
    proc: asyncio.subprocess.Process | None = None
    model_id: str | None = None
    embedding_dim: int | None = None
    ready: bool = False
    has_started_once: bool = False
    has_attempted_start: bool = False
    consecutive_start_failures: int = 0
    next_recovery_at: float = 0.0
    restarts: int = 0
    last_error: str | None = None
    stderr_chunks: deque[bytes] = field(default_factory=deque)
    stderr_bytes: int = 0
    stderr_task: asyncio.Task[None] | None = None

    @property
    def is_alive_and_ready(self) -> bool:
        return bool(self.ready and self.proc is not None and self.proc.returncode is None and self.model_id)

    def get_stderr_tail(self) -> str:
        return b"".join(self.stderr_chunks).decode("utf-8", errors="replace")


@dataclass
class _LoopState:
    """Event-loop-bound coordination primitives for an EmbeddingWorkerPool."""

    loop: asyncio.AbstractEventLoop
    idle_slots: deque[_WorkerSlot]
    waiters: deque[asyncio.Future[_WorkerSlot]]


class EmbeddingWorkerPool:
    """Manages K warm persistent stdio JSON-lines ``svc_embed.services.harrier`` subprocesses with bounded queuing."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        num_workers: int = DEFAULT_EMBED_WORKERS,
        onnx_intra_op_threads: int | None = None,
        max_queue_depth: int = DEFAULT_MAX_QUEUE_DEPTH,
        model_dir: str | Path | None = None,
        variant: str | None = None,
        max_batch_size: int = DEFAULT_MAX_EMBED_BATCH_SIZE,
        max_text_chars: int = DEFAULT_MAX_EMBED_TEXT_CHARS,
        startup_timeout_seconds: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
        request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        worker_argv: Sequence[str] | None = None,
        host_env: Mapping[str, str] | None = None,
        on_restart: Callable[[], None] | None = None,
        on_queue_depth_change: Callable[[int], None] | None = None,
        on_queue_rejected: Callable[[], None] | None = None,
        on_ready_workers_change: Callable[[int], None] | None = None,
    ) -> None:
        if isinstance(num_workers, bool) or num_workers < 1:
            raise ValueError("num_workers must be >= 1.")
        if onnx_intra_op_threads is not None and (isinstance(onnx_intra_op_threads, bool) or onnx_intra_op_threads < 1):
            raise ValueError("onnx_intra_op_threads must be >= 1.")
        if isinstance(max_queue_depth, bool) or max_queue_depth < 0:
            raise ValueError("max_queue_depth must be >= 0.")
        if isinstance(max_batch_size, bool) or max_batch_size < 1:
            raise ValueError("max_batch_size must be >= 1.")
        if isinstance(max_text_chars, bool) or max_text_chars < 1:
            raise ValueError("max_text_chars must be >= 1.")
        if not math.isfinite(startup_timeout_seconds) or startup_timeout_seconds <= 0:
            raise ValueError("startup_timeout_seconds must be a finite positive number.")
        if not math.isfinite(request_timeout_seconds) or request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be a finite positive number.")

        self.enabled = bool(enabled)
        self.num_workers = int(num_workers)
        self.onnx_intra_op_threads = int(onnx_intra_op_threads) if onnx_intra_op_threads is not None else None
        self.max_queue_depth = int(max_queue_depth)
        self.model_dir = Path(model_dir).resolve() if model_dir is not None else None
        self.variant = variant.strip() if isinstance(variant, str) and variant.strip() else None
        self.max_batch_size = int(max_batch_size)
        self.max_text_chars = int(max_text_chars)
        self.startup_timeout_seconds = float(startup_timeout_seconds)
        self.request_timeout_seconds = float(request_timeout_seconds)
        self._worker_argv = list(worker_argv) if worker_argv is not None else None
        self._host_env = dict(host_env) if host_env is not None else None

        self._on_restart = on_restart
        self._on_queue_depth_change = on_queue_depth_change
        self._on_queue_rejected = on_queue_rejected
        self._on_ready_workers_change = on_ready_workers_change

        self._slots: list[_WorkerSlot] = [_WorkerSlot(slot_id=idx) for idx in range(self.num_workers)]
        self._loop_state: _LoopState | None = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._reap_tasks: set[asyncio.Task[None]] = set()
        self._recovery_timer_task: asyncio.Task[None] | None = None
        self._recovery_timer_deadline: float = 0.0
        self._respawn_retry_delay_seconds: float = 0.25
        self._respawn_max_retry_delay_seconds: float = 30.0
        self._closed = False
        self._model_id: str | None = None
        self._embedding_dim: int | None = None
        self._last_error: str | None = None
        self._total_restarts: int = 0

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

    def _ensure_loop_state(self) -> _LoopState:
        loop = asyncio.get_running_loop()
        if self._loop_state is None or self._loop_state.loop is not loop:
            self._loop_state = _LoopState(
                loop=loop,
                idle_slots=deque(self._slots),
                waiters=deque(),
            )
        return self._loop_state

    def _notify_queue_depth(self, depth: int) -> None:
        if self._on_queue_depth_change is not None:
            self._on_queue_depth_change(depth)

    def _notify_ready_workers(self) -> None:
        if self._on_ready_workers_change is not None:
            self._on_ready_workers_change(self.workers_ready)

    def _record_restart(self, slot: _WorkerSlot) -> None:
        slot.restarts += 1
        self._total_restarts += 1
        if self._on_restart is not None:
            self._on_restart()

    @property
    def workers_ready(self) -> int:
        return sum(1 for slot in self._slots if slot.is_alive_and_ready)

    @property
    def queue_depth(self) -> int:
        if self._loop_state is None:
            return 0
        return len(self._loop_state.waiters)

    @property
    def total_restarts(self) -> int:
        return self._total_restarts

    @property
    def is_ready(self) -> bool:
        return (not self.enabled) or (self.workers_ready >= 1)

    @property
    def status(self) -> dict[str, Any]:
        ready_count = self.workers_ready
        model_id = next((s.model_id for s in self._slots if s.is_alive_and_ready), self._model_id)
        embedding_dim = next((s.embedding_dim for s in self._slots if s.is_alive_and_ready), self._embedding_dim)
        return {
            "enabled": self.enabled,
            "ready": (not self.enabled) or (ready_count >= 1),
            "workers_ready": ready_count,
            "workers_total": self.num_workers,
            "queue_depth": self.queue_depth,
            "model_id": model_id,
            "embedding_dim": embedding_dim,
            "worker_restarts": self._total_restarts,
            "last_error": self._last_error,
        }

    def _build_worker_argv(self) -> list[str]:
        if self._worker_argv is not None:
            return list(self._worker_argv)
        argv = [sys.executable, "-m", "svc_embed.services.harrier"]
        if self.model_dir is not None:
            argv.extend(["--model-dir", str(self.model_dir)])
        if self.variant:
            argv.extend(["--variant", self.variant])
        return argv

    def _start_stderr_drain(self, slot: _WorkerSlot, stream: asyncio.StreamReader | None) -> None:
        slot.stderr_chunks.clear()
        slot.stderr_bytes = 0
        if stream is None:
            slot.stderr_task = None
            return

        async def _drain() -> None:
            try:
                while True:
                    chunk = await stream.read(1024)
                    if not chunk:
                        break
                    if len(chunk) >= _MAX_STDERR_BUFFER_BYTES:
                        slot.stderr_chunks.clear()
                        slot.stderr_chunks.append(chunk[-_MAX_STDERR_BUFFER_BYTES:])
                        slot.stderr_bytes = _MAX_STDERR_BUFFER_BYTES
                        continue
                    slot.stderr_chunks.append(chunk)
                    slot.stderr_bytes += len(chunk)
                    while slot.stderr_bytes > _MAX_STDERR_BUFFER_BYTES and slot.stderr_chunks:
                        overflow = slot.stderr_bytes - _MAX_STDERR_BUFFER_BYTES
                        head = slot.stderr_chunks[0]
                        if len(head) <= overflow:
                            slot.stderr_chunks.popleft()
                            slot.stderr_bytes -= len(head)
                        else:
                            slot.stderr_chunks[0] = head[overflow:]
                            slot.stderr_bytes -= overflow
            except (asyncio.CancelledError, OSError):
                pass

        slot.stderr_task = asyncio.create_task(_drain())

    def _force_kill_proc_and_stderr(
        self,
        proc: asyncio.subprocess.Process | None,
        stderr_task: asyncio.Task[None] | None,
    ) -> None:
        """Synchronously SIGKILL a live subprocess and cancel its stderr drain task (cancellation-safe)."""
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()

    def _schedule_reap(
        self,
        proc: asyncio.subprocess.Process | None,
        stderr_task: asyncio.Task[None] | None,
    ) -> None:
        """Reap an already-killed subprocess and finish cancelling its stderr drain task in the background."""
        if (proc is None or proc.returncode is not None) and (stderr_task is None or stderr_task.done()):
            return

        async def _reap() -> None:
            if proc is not None and proc.returncode is None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
            if stderr_task is not None:
                if not stderr_task.done():
                    stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await stderr_task

        task = asyncio.create_task(_reap())
        self._reap_tasks.add(task)
        task.add_done_callback(self._reap_tasks.discard)

    async def _terminate_slot_proc(self, slot: _WorkerSlot, *, force_kill: bool = False) -> None:
        proc = slot.proc
        stderr_task = slot.stderr_task
        slot.proc = None
        slot.stderr_task = None
        slot.ready = False
        slot.model_id = None
        slot.embedding_dim = None
        self._notify_ready_workers()

        try:
            if proc is not None and proc.returncode is None:
                if force_kill:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                else:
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
        except BaseException:
            self._force_kill_proc_and_stderr(proc, stderr_task)
            self._schedule_reap(proc, stderr_task)
            raise

    async def _start_slot_proc(
        self,
        slot: _WorkerSlot,
        *,
        is_respawn: bool = False,
        timeout_seconds: float | None = None,
    ) -> asyncio.subprocess.Process:
        if slot.is_alive_and_ready and slot.proc is not None:
            return slot.proc

        slot.has_attempted_start = True
        await self._terminate_slot_proc(slot, force_kill=True)
        if is_respawn or slot.has_started_once:
            self._record_restart(slot)

        effective_startup_timeout = self.startup_timeout_seconds
        request_bounded = False
        if timeout_seconds is not None:
            request_bounded = timeout_seconds < self.startup_timeout_seconds
            effective_startup_timeout = min(self.startup_timeout_seconds, timeout_seconds)

        argv = self._build_worker_argv()
        env = _minimal_embed_env(
            model_dir=self.model_dir,
            variant=self.variant,
            host_env=self._host_env,
            num_workers=self.num_workers,
            onnx_intra_op_threads=self.onnx_intra_op_threads,
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_SUBPROCESS_STREAM_LIMIT_BYTES,
            )
        except OSError as exc:
            slot.consecutive_start_failures += 1
            msg = f"Failed to launch embed worker slot {slot.slot_id}: {exc}"
            slot.last_error = msg
            self._last_error = msg
            raise EmbeddingPoolError(
                msg,
                status_code=503,
                public_message="Embedding worker unavailable.",
            ) from exc

        slot.proc = proc
        self._start_stderr_drain(slot, proc.stderr)
        assert proc.stdout is not None
        try:
            try:
                ready_line = await asyncio.wait_for(proc.stdout.readline(), timeout=effective_startup_timeout)
            except TimeoutError as exc:
                await self._terminate_slot_proc(slot, force_kill=True)
                slot.consecutive_start_failures += 1
                if request_bounded:
                    msg = (
                        f"Embedding request timed out waiting for worker slot {slot.slot_id} startup "
                        f"after {self.request_timeout_seconds}s."
                    )
                    slot.last_error = msg
                    self._last_error = msg
                    raise EmbeddingPoolError(
                        msg,
                        status_code=504,
                        public_message="Embedding request timed out.",
                    ) from exc
                msg = (
                    f"Embedding worker slot {slot.slot_id} timed out during startup "
                    f"after {self.startup_timeout_seconds}s."
                )
                slot.last_error = msg
                self._last_error = msg
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Embedding worker startup timed out.",
                ) from exc
            except ValueError as exc:
                await self._terminate_slot_proc(slot, force_kill=True)
                slot.consecutive_start_failures += 1
                msg = "Embedding worker handshake exceeded stream limit."
                slot.last_error = msg
                self._last_error = msg
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Embedding worker handshake failed.",
                ) from exc

            if not ready_line:
                if slot.stderr_task is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(asyncio.shield(slot.stderr_task), timeout=0.5)
                stderr_tail = slot.get_stderr_tail().strip()[:200]
                await self._terminate_slot_proc(slot, force_kill=True)
                slot.consecutive_start_failures += 1
                msg = f"Embedding worker slot {slot.slot_id} exited before ready: {stderr_tail}"
                slot.last_error = msg
                self._last_error = msg
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Embedding weights or runtime unavailable.",
                )

            try:
                ready_payload = orjson.loads(ready_line)
            except orjson.JSONDecodeError as exc:
                await self._terminate_slot_proc(slot, force_kill=True)
                slot.consecutive_start_failures += 1
                msg = "Embedding worker emitted invalid JSON handshake."
                slot.last_error = msg
                self._last_error = msg
                raise EmbeddingPoolError(
                    msg,
                    status_code=503,
                    public_message="Embedding worker handshake failed.",
                ) from exc

            if not isinstance(ready_payload, dict) or not ready_payload.get("ready"):
                err_msg = (
                    str(ready_payload.get("error") or "Embedding worker not ready.")
                    if isinstance(ready_payload, dict)
                    else "Embedding worker not ready."
                )
                await self._terminate_slot_proc(slot, force_kill=True)
                slot.consecutive_start_failures += 1
                slot.last_error = err_msg[:300]
                self._last_error = slot.last_error
                raise EmbeddingPoolError(
                    slot.last_error,
                    status_code=503,
                    public_message="Embedding weights or runtime unavailable.",
                )
        except EmbeddingPoolError:
            raise
        except BaseException:
            killed_proc = slot.proc
            killed_stderr = slot.stderr_task
            slot.proc = None
            slot.stderr_task = None
            slot.ready = False
            slot.model_id = None
            slot.embedding_dim = None
            self._force_kill_proc_and_stderr(killed_proc, killed_stderr)
            self._schedule_reap(killed_proc, killed_stderr)
            self._notify_ready_workers()
            raise

        slot.model_id = str(ready_payload.get("model_id") or "harrier-onnx")
        raw_dim = ready_payload.get("embedding_dim")
        slot.embedding_dim = int(raw_dim) if isinstance(raw_dim, int) and not isinstance(raw_dim, bool) else 1024
        slot.ready = True
        slot.has_started_once = True
        slot.has_attempted_start = True
        slot.consecutive_start_failures = 0
        slot.next_recovery_at = 0.0
        slot.last_error = None
        self._model_id = slot.model_id
        self._embedding_dim = slot.embedding_dim
        self._last_error = None
        self._notify_ready_workers()
        return proc

    def _pop_preferred_idle_slot(self, state: _LoopState) -> _WorkerSlot | None:
        """Pop an idle slot preferring alive+ready workers, then fresh slots, avoiding dead slots when healthy ones exist."""
        if not state.idle_slots:
            return None
        for idx, candidate in enumerate(state.idle_slots):
            if candidate.is_alive_and_ready:
                del state.idle_slots[idx]
                return candidate
        for idx, candidate in enumerate(state.idle_slots):
            if not candidate.has_attempted_start:
                del state.idle_slots[idx]
                return candidate
        if self.workers_ready > 0:
            return None
        return state.idle_slots.popleft()

    def _release_slot(self, state: _LoopState, slot: _WorkerSlot) -> None:
        if slot.is_alive_and_ready or self.workers_ready == 0:
            while state.waiters:
                waiter = state.waiters.popleft()
                if not waiter.done():
                    waiter.set_result(slot)
                    self._notify_queue_depth(len(state.waiters))
                    return
        state.idle_slots.append(slot)
        self._notify_queue_depth(len(state.waiters))

    async def _acquire_slot(
        self,
        state: _LoopState,
        *,
        timeout_seconds: float | None = None,
    ) -> _WorkerSlot:
        if not state.waiters:
            preferred = self._pop_preferred_idle_slot(state)
            if preferred is not None:
                return preferred
        if len(state.waiters) >= self.max_queue_depth:
            if self._on_queue_rejected is not None:
                self._on_queue_rejected()
            raise EmbeddingPoolOverloadedError(
                f"Embedding pending queue reached limit ({self.max_queue_depth}).",
                public_message="Embedding worker pool is overloaded; please retry.",
                retry_after=1,
            )

        wait_timeout = self.request_timeout_seconds if timeout_seconds is None else timeout_seconds
        waiter: asyncio.Future[_WorkerSlot] = state.loop.create_future()
        state.waiters.append(waiter)
        self._notify_queue_depth(len(state.waiters))
        try:
            return await asyncio.wait_for(asyncio.shield(waiter), timeout=wait_timeout)
        except TimeoutError as exc:
            if waiter.done() and not waiter.cancelled() and waiter.exception() is None:
                self._release_slot(state, waiter.result())
            else:
                waiter.cancel()
                with contextlib.suppress(ValueError):
                    state.waiters.remove(waiter)
                self._notify_queue_depth(len(state.waiters))
            raise EmbeddingPoolError(
                f"Timed out waiting for an available embedding worker after {self.request_timeout_seconds}s.",
                status_code=504,
                public_message="Embedding request timed out waiting for worker.",
            ) from exc
        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled() and waiter.exception() is None:
                self._release_slot(state, waiter.result())
            else:
                waiter.cancel()
                with contextlib.suppress(ValueError):
                    state.waiters.remove(waiter)
                self._notify_queue_depth(len(state.waiters))
            raise

    def _compute_recovery_backoff(self, failures: int) -> float:
        exponent = max(0, min(failures - 1, 10))
        cap = max(self._respawn_max_retry_delay_seconds, self._respawn_retry_delay_seconds)
        return min(cap, self._respawn_retry_delay_seconds * (2**exponent))

    def _schedule_deferred_recovery(self, state: _LoopState, delay_seconds: float) -> None:
        if not self.enabled or self._closed:
            return
        wait_for = max(0.0, delay_seconds)
        target_deadline = time.monotonic() + wait_for
        if self._recovery_timer_task is not None and not self._recovery_timer_task.done():
            if target_deadline >= self._recovery_timer_deadline:
                return
            self._recovery_timer_task.cancel()

        async def _deferred() -> None:
            try:
                if wait_for > 0:
                    await asyncio.sleep(wait_for)
                if self.enabled and not self._closed and self._loop_state is state:
                    self.trigger_recovery()
            except asyncio.CancelledError:
                raise

        task = asyncio.create_task(_deferred())
        self._recovery_timer_task = task
        self._recovery_timer_deadline = target_deadline
        self._bg_tasks.add(task)

        def _clear_timer(done_task: asyncio.Task[None]) -> None:
            self._bg_tasks.discard(done_task)
            if self._recovery_timer_task is done_task:
                self._recovery_timer_task = None
                self._recovery_timer_deadline = 0.0

        task.add_done_callback(_clear_timer)

    def _schedule_respawn(self, state: _LoopState, slot: _WorkerSlot) -> None:
        async def _respawn() -> None:
            retry_delay: float | None = None
            try:
                if self.enabled and not self._closed:
                    try:
                        await self._start_slot_proc(slot, is_respawn=True)
                    except EmbeddingPoolError as exc:
                        _logger.warning("Background respawn failed for embed worker slot %d: %s", slot.slot_id, exc)
                        retry_delay = self._compute_recovery_backoff(slot.consecutive_start_failures)
                        slot.next_recovery_at = time.monotonic() + retry_delay
            except asyncio.CancelledError:
                await self._terminate_slot_proc(slot, force_kill=True)
                raise
            finally:
                if self._closed:
                    await self._terminate_slot_proc(slot, force_kill=True)
                else:
                    self._release_slot(state, slot)
                    if retry_delay is not None and self.enabled and not self._closed:
                        self._schedule_deferred_recovery(state, retry_delay)

        task = asyncio.create_task(_respawn())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def trigger_recovery(self) -> int:
        """Schedule background respawns for dead idle slots (including dead-on-boot) past their backoff."""
        if not self.enabled or self._closed or self._loop_state is None:
            return 0
        state = self._loop_state
        now = time.monotonic()
        scheduled = 0
        earliest_next_retry: float | None = None
        remaining: deque[_WorkerSlot] = deque()
        while state.idle_slots:
            slot = state.idle_slots.popleft()
            if slot.has_attempted_start and not slot.is_alive_and_ready:
                if now >= slot.next_recovery_at:
                    self._schedule_respawn(state, slot)
                    scheduled += 1
                else:
                    wait_remaining = slot.next_recovery_at - now
                    if earliest_next_retry is None or wait_remaining < earliest_next_retry:
                        earliest_next_retry = wait_remaining
                    remaining.append(slot)
            else:
                remaining.append(slot)
        state.idle_slots.extend(remaining)
        if earliest_next_retry is not None:
            self._schedule_deferred_recovery(state, earliest_next_retry)
        return scheduled

    async def start(self) -> int:
        """Warm all K worker subprocesses concurrently; dead-on-boot slots schedule automatic backoff recovery."""
        self._closed = False
        state = self._ensure_loop_state()
        if not self.enabled:
            self._notify_ready_workers()
            return 0

        claimed: list[_WorkerSlot] = []
        while state.idle_slots:
            claimed.append(state.idle_slots.popleft())

        failed_slots: list[_WorkerSlot] = []

        async def _warm(slot: _WorkerSlot) -> None:
            try:
                if not self._closed:
                    await self._start_slot_proc(slot)
            except EmbeddingPoolError as exc:
                _logger.warning("Warm startup skipped/failed for embed worker slot %d: %s", slot.slot_id, exc)
                slot.next_recovery_at = time.monotonic() + self._respawn_retry_delay_seconds
                failed_slots.append(slot)
            finally:
                if self._closed:
                    await self._terminate_slot_proc(slot, force_kill=True)
                else:
                    self._release_slot(state, slot)

        if claimed:
            await asyncio.gather(*(_warm(slot) for slot in claimed))
        if failed_slots and not self._closed:
            self._schedule_deferred_recovery(state, self._respawn_retry_delay_seconds)
        self._notify_ready_workers()
        return self.workers_ready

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

    async def embed(self, texts: Sequence[str], *, is_query: bool = False) -> dict[str, Any]:
        """Encode texts concurrently across idle K workers with bounded queuing, timeout respawn, and crash retry."""
        cleaned = self.validate_inputs(texts, is_query=is_query)
        if not self.enabled:
            raise EmbeddingPoolError(
                "Remote embeddings are disabled on this svc-embed instance.",
                status_code=503,
                public_message="Remote embeddings are disabled.",
            )
        if self._closed:
            raise EmbeddingPoolError(
                "Embedding worker pool is shutting down.",
                status_code=503,
                public_message="Embedding worker pool is shutting down.",
            )

        state = self._ensure_loop_state()
        deadline = time.monotonic() + self.request_timeout_seconds

        def _remaining_budget(stage: str) -> float:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._last_error = f"Embedding request timed out during {stage} after {self.request_timeout_seconds}s."
                raise EmbeddingPoolError(
                    self._last_error,
                    status_code=504,
                    public_message="Embedding request timed out.",
                )
            return remaining

        slot = await self._acquire_slot(state, timeout_seconds=self.request_timeout_seconds)
        try:
            last_exc: EmbeddingPoolError | None = None
            for attempt in range(2):
                if not self.enabled or self._closed:
                    raise EmbeddingPoolError(
                        "Embedding worker pool is unavailable.",
                        status_code=503,
                        public_message="Embedding worker pool is unavailable.",
                    )
                start_budget = _remaining_budget("worker startup")
                proc = await self._start_slot_proc(slot, timeout_seconds=start_budget)
                assert proc.stdin is not None and proc.stdout is not None
                req_id = secrets.token_hex(8)
                req_line = (
                    orjson.dumps({"id": req_id, "op": "embed", "texts": cleaned, "is_query": bool(is_query)}) + b"\n"
                )
                try:
                    drain_budget = _remaining_budget("request write")
                    proc.stdin.write(req_line)
                    await asyncio.wait_for(proc.stdin.drain(), timeout=drain_budget)
                    read_budget = deadline - time.monotonic()
                    if read_budget <= 0:
                        raise TimeoutError
                    resp_line = await asyncio.wait_for(proc.stdout.readline(), timeout=read_budget)
                except asyncio.CancelledError:
                    # A cancelled in-flight RPC leaves a pending response on stdout; kill immediately to prevent desync.
                    killed_proc = slot.proc
                    killed_stderr = slot.stderr_task
                    slot.proc = None
                    slot.stderr_task = None
                    slot.ready = False
                    slot.model_id = None
                    slot.embedding_dim = None
                    self._force_kill_proc_and_stderr(killed_proc, killed_stderr)
                    self._schedule_reap(killed_proc, killed_stderr)
                    self._notify_ready_workers()
                    raise
                except TimeoutError as exc:
                    await self._terminate_slot_proc(slot, force_kill=True)
                    self._last_error = f"Embedding request timed out after {self.request_timeout_seconds}s."
                    slot.last_error = self._last_error
                    raise EmbeddingPoolError(
                        self._last_error,
                        status_code=504,
                        public_message="Embedding request timed out.",
                    ) from exc
                except ValueError as exc:
                    await self._terminate_slot_proc(slot, force_kill=True)
                    self._last_error = "Embedding worker response exceeded stream limit."
                    slot.last_error = self._last_error
                    raise EmbeddingPoolError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding worker response exceeded maximum size.",
                    ) from exc
                except (OSError, BrokenPipeError, ConnectionResetError) as exc:
                    await self._terminate_slot_proc(slot, force_kill=True)
                    last_exc = EmbeddingPoolError(
                        f"Embedding worker pipe broken: {exc}",
                        status_code=503,
                        public_message="Embedding worker crashed; please retry.",
                    )
                    slot.last_error = str(last_exc)
                    self._last_error = slot.last_error
                    if attempt == 0:
                        continue
                    raise last_exc from exc

                if not resp_line:
                    await self._terminate_slot_proc(slot, force_kill=True)
                    last_exc = EmbeddingPoolError(
                        "Embedding worker closed stdout unexpectedly.",
                        status_code=503,
                        public_message="Embedding worker unavailable.",
                    )
                    slot.last_error = str(last_exc)
                    self._last_error = slot.last_error
                    if attempt == 0:
                        continue
                    raise last_exc

                try:
                    resp = orjson.loads(resp_line)
                except orjson.JSONDecodeError as exc:
                    await self._terminate_slot_proc(slot, force_kill=True)
                    self._last_error = "Embedding worker returned invalid JSON."
                    slot.last_error = self._last_error
                    raise EmbeddingPoolError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding worker returned invalid JSON.",
                    ) from exc

                if not isinstance(resp, dict) or resp.get("id") != req_id:
                    await self._terminate_slot_proc(slot, force_kill=True)
                    self._last_error = "Embedding worker framing mismatch."
                    slot.last_error = self._last_error
                    raise EmbeddingPoolError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding worker framing error.",
                    )

                if resp.get("error"):
                    self._last_error = str(resp["error"])[:300]
                    slot.last_error = self._last_error
                    raise EmbeddingPoolError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding computation failed.",
                    )

                embeddings_b64 = resp.get("embeddings_b64")
                if (
                    not isinstance(embeddings_b64, list)
                    or len(embeddings_b64) != len(cleaned)
                    or not all(isinstance(v, str) for v in embeddings_b64)
                ):
                    self._last_error = "Embedding worker returned unexpected vector count or type."
                    slot.last_error = self._last_error
                    raise EmbeddingPoolError(
                        self._last_error,
                        status_code=503,
                        public_message="Embedding worker returned unexpected output.",
                    )

                raw_dim = resp.get("embedding_dim")
                resolved_dim = (
                    int(raw_dim)
                    if isinstance(raw_dim, int) and not isinstance(raw_dim, bool)
                    else (slot.embedding_dim or self._embedding_dim or 1024)
                )
                return {
                    "model_id": str(resp.get("model_id") or slot.model_id or self._model_id or "harrier-onnx"),
                    "embedding_dim": resolved_dim,
                    "embeddings_b64": embeddings_b64,
                }

            assert last_exc is not None
            raise last_exc
        finally:
            if self.enabled and not self._closed and not slot.is_alive_and_ready and slot.has_attempted_start:
                if slot.consecutive_start_failures == 0:
                    self._schedule_respawn(state, slot)
                else:
                    retry_delay = self._compute_recovery_backoff(slot.consecutive_start_failures)
                    slot.next_recovery_at = time.monotonic() + retry_delay
                    self._release_slot(state, slot)
                    self._schedule_deferred_recovery(state, retry_delay)
            else:
                self._release_slot(state, slot)

    async def stop(self) -> None:
        """Alias for aclose()."""
        await self.aclose()

    async def aclose(self) -> None:
        """Gracefully terminate all persistent worker subprocesses and reject pending waiters."""
        self._closed = True
        if self._recovery_timer_task is not None and not self._recovery_timer_task.done():
            self._recovery_timer_task.cancel()
        if self._loop_state is not None:
            while self._loop_state.waiters:
                waiter = self._loop_state.waiters.popleft()
                if not waiter.done():
                    waiter.set_exception(
                        EmbeddingPoolError(
                            "Embedding worker pool is shutting down.",
                            status_code=503,
                            public_message="Embedding worker pool is shutting down.",
                        )
                    )
            self._notify_queue_depth(0)

        while self._bg_tasks:
            bg_tasks = list(self._bg_tasks)
            for task in bg_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*bg_tasks, return_exceptions=True)

        await asyncio.gather(*(self._terminate_slot_proc(slot) for slot in self._slots), return_exceptions=True)

        while self._reap_tasks:
            reap_tasks = list(self._reap_tasks)
            await asyncio.gather(*reap_tasks, return_exceptions=True)

        self._notify_ready_workers()


def create_pool_from_env(
    env: Mapping[str, str] | None = None,
    *,
    worker_argv: Sequence[str] | None = None,
    on_restart: Callable[[], None] | None = None,
    on_queue_depth_change: Callable[[int], None] | None = None,
    on_queue_rejected: Callable[[], None] | None = None,
    on_ready_workers_change: Callable[[int], None] | None = None,
) -> EmbeddingWorkerPool:
    """Construct an EmbeddingWorkerPool from canonical svc-embed environment variables."""
    source = os.environ if env is None else env
    settings = load_svc_embed_settings(source)

    return EmbeddingWorkerPool(
        enabled=settings.enabled,
        num_workers=settings.num_workers,
        onnx_intra_op_threads=settings.onnx_intra_op_threads,
        max_queue_depth=settings.max_queue_depth,
        model_dir=settings.model_dir,
        variant=settings.variant,
        max_batch_size=settings.max_batch_size,
        max_text_chars=settings.max_text_chars,
        startup_timeout_seconds=settings.startup_timeout_seconds,
        request_timeout_seconds=settings.request_timeout_seconds,
        worker_argv=worker_argv,
        host_env=source,
        on_restart=on_restart,
        on_queue_depth_change=on_queue_depth_change,
        on_queue_rejected=on_queue_rejected,
        on_ready_workers_change=on_ready_workers_change,
    )


__all__ = [
    "DEFAULT_EMBED_WORKERS",
    "DEFAULT_MAX_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_EMBED_TEXT_CHARS",
    "DEFAULT_MAX_QUEUE_DEPTH",
    "DEFAULT_REQUEST_TIMEOUT_SECONDS",
    "DEFAULT_STARTUP_TIMEOUT_SECONDS",
    "EmbeddingPoolError",
    "EmbeddingPoolOverloadedError",
    "EmbeddingWorkerPool",
    "create_pool_from_env",
]
