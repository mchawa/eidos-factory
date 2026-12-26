"""Goose (aaif-goose/goose, Apache-2.0) CLI and ACP stdio harness adapter."""

from __future__ import annotations

import contextlib
import os
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import orjson

from eidos_factory.adapters.base import AdapterRequest, AdapterResult, AdapterUsage
from eidos_factory.config.schema import validate_sandbox_env_key

_SAFE_BASE_ENV_KEYS: tuple[str, ...] = ("PATH", "TMPDIR", "LANG", "TERM")
_MAX_CAPTURE_BYTES = 4 * 1024 * 1024
_ACP_READ_ONLY_TOOL_KINDS: frozenset[str] = frozenset({"read", "search"})
_ACP_SUCCESS_STOP_REASONS: frozenset[str] = frozenset({"", "end_turn"})


def parse_goose_usage(stdout: str) -> AdapterUsage:
    """Best-effort extraction of token counts from Goose JSON or JSON-lines output (including metadata.usage)."""
    input_tokens: int | None = None
    output_tokens: int | None = None

    candidates: list[dict[str, Any]] = []
    stripped = stdout.strip()
    if not stripped:
        return AdapterUsage()

    try:
        parsed = orjson.loads(stripped)
        if isinstance(parsed, dict):
            candidates.append(parsed)
    except orjson.JSONDecodeError:
        for line in stripped.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                item = orjson.loads(line)
            except orjson.JSONDecodeError:
                continue
            if isinstance(item, dict):
                candidates.append(item)

    for obj in candidates:
        usage_sources: list[dict[str, Any]] = []
        raw_usage = obj.get("usage")
        if isinstance(raw_usage, dict):
            usage_sources.append(raw_usage)
        metadata = obj.get("metadata")
        if isinstance(metadata, dict) and isinstance(metadata.get("usage"), dict):
            usage_sources.append(metadata["usage"])
        result_obj = obj.get("result")
        if isinstance(result_obj, dict) and isinstance(result_obj.get("usage"), dict):
            usage_sources.append(result_obj["usage"])
        if not usage_sources:
            usage_sources.append(obj)

        for usage_obj in usage_sources:
            for key in ("input_tokens", "inputTokens", "prompt_tokens"):
                val = usage_obj.get(key)
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    input_tokens = val
            for key in ("output_tokens", "outputTokens", "completion_tokens"):
                val = usage_obj.get(key)
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    output_tokens = val

    return AdapterUsage(input_tokens=input_tokens, output_tokens=output_tokens)


def _select_acp_permission_outcome(
    options: Any,
    *,
    read_only: bool,
    tool_call: Any = None,
) -> dict[str, Any]:
    """Select an ACP request_permission response honoring read_only mode and toolCall.kind."""
    allow = not read_only
    if read_only and isinstance(tool_call, Mapping):
        kind = str(tool_call.get("kind", "")).strip().lower()
        if kind in _ACP_READ_ONLY_TOOL_KINDS:
            allow = True

    if not allow:
        if isinstance(options, list):
            for opt in options:
                if isinstance(opt, dict) and str(opt.get("kind", "")).startswith("reject"):
                    option_id = opt.get("optionId")
                    if isinstance(option_id, str):
                        return {"outcome": "selected", "optionId": option_id}
        return {"outcome": "cancelled"}

    allowed_kinds: tuple[str, ...] = ("allow_once",) if read_only else ("allow_once", "allow_always")
    if isinstance(options, list):
        for preferred in allowed_kinds:
            for opt in options:
                if isinstance(opt, dict) and opt.get("kind") == preferred:
                    option_id = opt.get("optionId")
                    if isinstance(option_id, str):
                        return {"outcome": "selected", "optionId": option_id}
    return {"outcome": "cancelled"}


def _terminate_process_group(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


class GooseAdapter:
    """Adapter invoking aaif-goose/goose in headless CLI JSON or ACP stdio mode."""

    name: str = "goose"

    def __init__(self, binary: str = "goose") -> None:
        self.binary = binary

    def build_command(self, request: AdapterRequest) -> list[str]:
        """Build argv for goose run (CLI JSON) or goose acp (JSON-RPC 2.0 stdio)."""
        if request.mode == "acp":
            return [self.binary, "acp"]
        return [
            self.binary,
            "run",
            "--no-session",
            "--output-format",
            "json",
            "--max-turns",
            str(request.max_turns),
            "--max-tool-repetitions",
            str(request.max_tool_repetitions),
            f"--text={request.prompt}",
        ]

    def build_env(self, request: AdapterRequest, host_env: Mapping[str, str]) -> dict[str, str]:
        """Build a minimal env forwarding only safe baseline keys, GOOSE_*, and request.api_key_env (never host HOME)."""
        validate_sandbox_env_key(request.api_key_env, allow_api_key=True)
        env: dict[str, str] = {}
        for key in _SAFE_BASE_ENV_KEYS:
            if key in host_env:
                env[key] = host_env[key]

        for key, value in request.extra_env.items():
            validate_sandbox_env_key(key, allow_api_key=False)
            if "\x00" in value or "\n" in value or "\r" in value:
                raise ValueError(f"Invalid control character in extra_env value for '{key}'.")
            env[key] = value

        env["GOOSE_PROVIDER"] = request.provider
        env["GOOSE_MODEL"] = request.model
        env["GOOSE_MAX_TURNS"] = str(request.max_turns)
        env["GOOSE_MAX_TOOL_REPETITIONS"] = str(request.max_tool_repetitions)
        env["GOOSE_DISABLE_KEYRING"] = "1"
        env["GOOSE_MODE"] = "smart_approve" if request.read_only else "auto"

        if request.api_key_env in host_env:
            key_val = host_env[request.api_key_env].strip()
            if "\x00" in key_val or "\n" in key_val or "\r" in key_val:
                raise ValueError(f"Invalid control character in API key env value for '{request.api_key_env}'.")
            if key_val:
                env[request.api_key_env] = key_val
                # aaif-goose's Google provider reads GOOGLE_API_KEY; mirror GEMINI_API_KEY when configured for google.
                if request.provider.strip().lower() == "google" and request.api_key_env == "GEMINI_API_KEY":
                    env["GOOGLE_API_KEY"] = key_val

        return env

    def run(self, request: AdapterRequest, host_env: Mapping[str, str] | None = None) -> AdapterResult:
        """Execute Goose locally (CLI JSON or ACP stdio) with shell=False, isolated HOME, and timeout control."""
        effective_host_env = os.environ if host_env is None else host_env
        cmd = self.build_command(request)
        env = self.build_env(request, effective_host_env)
        isolated_home = Path(tempfile.mkdtemp(prefix="eidos-goose-home-"))
        os.chmod(isolated_home, 0o700)
        env["HOME"] = str(isolated_home)
        env.setdefault("TMPDIR", str(isolated_home))
        try:
            if request.mode == "acp":
                return self.run_acp_process(request, cmd, env, cwd=request.workspace)
            return self._run_cli(request, cmd, env)
        finally:
            shutil.rmtree(isolated_home, ignore_errors=True)

    def _run_cli(self, request: AdapterRequest, cmd: list[str], env: dict[str, str]) -> AdapterResult:
        start = time.monotonic()
        proc = subprocess.Popen(
            cmd,
            cwd=request.workspace,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            start_new_session=True,
        )
        try:
            raw_out, raw_err = proc.communicate(timeout=request.timeout_seconds)
            duration = max(0.0, time.monotonic() - start)
            stdout = raw_out.decode("utf-8", errors="replace")
            stderr = raw_err.decode("utf-8", errors="replace")
            return AdapterResult(
                harness=self.name,
                provider=request.provider,
                model=request.model,
                mode="cli",
                exit_code=proc.returncode,
                timed_out=False,
                stdout=stdout,
                stderr=stderr,
                duration_seconds=duration,
                command=cmd,
                usage=parse_goose_usage(stdout),
            )
        except subprocess.TimeoutExpired:
            _terminate_process_group(proc)
            try:
                raw_out, raw_err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                raw_out, raw_err = b"", b""
            duration = max(0.0, time.monotonic() - start)
            return AdapterResult(
                harness=self.name,
                provider=request.provider,
                model=request.model,
                mode="cli",
                exit_code=124,
                timed_out=True,
                stdout=raw_out.decode("utf-8", errors="replace"),
                stderr=raw_err.decode("utf-8", errors="replace"),
                duration_seconds=duration,
                command=cmd,
            )

    def run_acp_process(
        self,
        request: AdapterRequest,
        cmd: list[str],
        env: dict[str, str],
        *,
        cwd: Path | None = None,
        session_cwd: str | None = None,
        on_timeout: Any = None,
    ) -> AdapterResult:
        """Drive an ACP JSON-RPC 2.0 stdio process (local goose acp or docker run -i goose acp) deadlock-free."""
        start = time.monotonic()
        deadline = start + request.timeout_seconds
        chunks: list[str] = []
        chunks_bytes = 0
        transcript: list[str] = []
        transcript_bytes = 0
        stderr_buf = bytearray()

        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            shell=False,
            start_new_session=True,
        )
        stdin = proc.stdin
        stdout = proc.stdout
        stderr = proc.stderr
        assert stdin is not None and stdout is not None and stderr is not None
        stdin_fd = stdin.fileno()
        stdout_fd = stdout.fileno()
        stderr_fd = stderr.fileno()
        os.set_blocking(stdin_fd, False)
        os.set_blocking(stdout_fd, False)
        os.set_blocking(stderr_fd, False)
        pending = bytearray()
        ready_lines: deque[bytes] = deque()
        ready_lines_bytes = 0
        ready_overflow = False
        dropping_oversized_line = False
        stdout_eof = False
        stderr_eof = False

        selector = selectors.DefaultSelector()
        selector.register(stdout_fd, selectors.EVENT_READ, data="stdout")
        selector.register(stderr_fd, selectors.EVENT_READ, data="stderr")

        def _drain_stderr_nonblocking() -> None:
            nonlocal stderr_eof
            if stderr_eof:
                return
            try:
                chunk = os.read(stderr_fd, 65536)
            except BlockingIOError:
                return
            except OSError:
                stderr_eof = True
                with contextlib.suppress(KeyError, ValueError):
                    selector.unregister(stderr_fd)
                return
            if not chunk:
                stderr_eof = True
                with contextlib.suppress(KeyError, ValueError):
                    selector.unregister(stderr_fd)
                return
            remaining_cap = _MAX_CAPTURE_BYTES - len(stderr_buf)
            if remaining_cap > 0:
                stderr_buf.extend(chunk[:remaining_cap])

        def _enqueue_ready_line(line_bytes: bytes) -> None:
            nonlocal ready_lines_bytes, ready_overflow
            if ready_lines_bytes + len(line_bytes) > _MAX_CAPTURE_BYTES:
                ready_overflow = True
                return
            ready_lines.append(line_bytes)
            ready_lines_bytes += len(line_bytes)

        def _read_stdout_nonblocking() -> None:
            nonlocal stdout_eof, dropping_oversized_line
            if stdout_eof:
                return
            try:
                chunk = os.read(stdout_fd, min(65536, _MAX_CAPTURE_BYTES))
            except BlockingIOError:
                return
            except OSError:
                chunk = b""
            if not chunk:
                stdout_eof = True
                with contextlib.suppress(KeyError, ValueError):
                    selector.unregister(stdout_fd)
                return
            pos = 0
            chunk_len = len(chunk)
            while pos < chunk_len:
                nl = chunk.find(b"\n", pos)
                if dropping_oversized_line:
                    if nl == -1:
                        return
                    dropping_oversized_line = False
                    pos = nl + 1
                    continue
                if nl == -1:
                    rem = chunk[pos:]
                    if len(pending) + len(rem) > _MAX_CAPTURE_BYTES:
                        pending.clear()
                        dropping_oversized_line = True
                    else:
                        pending.extend(rem)
                    return
                seg = chunk[pos : nl + 1]
                pos = nl + 1
                if len(pending) + len(seg) > _MAX_CAPTURE_BYTES:
                    pending.clear()
                    continue
                if pending:
                    pending.extend(seg)
                    _enqueue_ready_line(bytes(pending))
                    pending.clear()
                else:
                    _enqueue_ready_line(seg)

        def _send(payload: dict[str, Any], *, write_timeout: float | None = None) -> bool:
            raw = orjson.dumps(payload) + b"\n"
            view = memoryview(raw)
            offset = 0
            total = len(raw)
            write_deadline = deadline if write_timeout is None else (time.monotonic() + write_timeout)
            try:
                selector.register(stdin_fd, selectors.EVENT_WRITE, data="stdin")
            except (OSError, ValueError):
                return False
            try:
                while offset < total:
                    remaining = write_deadline - time.monotonic()
                    if remaining <= 0 or ready_overflow:
                        return False
                    events = selector.select(timeout=remaining)
                    if not events:
                        return False
                    for key, _ in events:
                        if key.data == "stderr":
                            _drain_stderr_nonblocking()
                        elif key.data == "stdout":
                            _read_stdout_nonblocking()
                            if ready_overflow:
                                return False
                        elif key.data == "stdin":
                            try:
                                written = os.write(stdin_fd, view[offset:])
                            except BlockingIOError:
                                continue
                            except (BrokenPipeError, OSError):
                                return False
                            if written == 0:
                                return False
                            offset += written
                return True
            finally:
                with contextlib.suppress(KeyError, ValueError):
                    selector.unregister(stdin_fd)

        def _readline_with_deadline() -> str | None:
            nonlocal ready_lines_bytes
            while True:
                if ready_lines:
                    line_bytes = ready_lines.popleft()
                    ready_lines_bytes = max(0, ready_lines_bytes - len(line_bytes))
                    return line_bytes.decode("utf-8", errors="replace")
                if stdout_eof:
                    if pending:
                        raw_line = bytes(pending)
                        pending.clear()
                        return raw_line.decode("utf-8", errors="replace")
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                events = selector.select(timeout=remaining)
                if not events:
                    return None
                for key, _ in events:
                    if key.data == "stderr":
                        _drain_stderr_nonblocking()
                    elif key.data == "stdout":
                        _read_stdout_nonblocking()

        def _read_until_response(req_id: int) -> dict[str, Any] | None:
            nonlocal transcript_bytes, chunks_bytes
            while True:
                line = _readline_with_deadline()
                if line is None:
                    return None
                stripped_line = line.rstrip("\r\n")
                if transcript_bytes < _MAX_CAPTURE_BYTES:
                    line_bytes = len(stripped_line.encode("utf-8", errors="replace"))
                    if transcript_bytes + line_bytes <= _MAX_CAPTURE_BYTES:
                        transcript.append(stripped_line)
                        transcript_bytes += line_bytes
                    else:
                        transcript_bytes = _MAX_CAPTURE_BYTES
                try:
                    msg = orjson.loads(line)
                except orjson.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("id") == req_id and ("result" in msg or "error" in msg):
                    return msg
                method = msg.get("method")
                if method == "session/update":
                    params = msg.get("params", {})
                    update = params.get("update", {}) if isinstance(params, dict) else {}
                    update_kind = update.get("sessionUpdate") if isinstance(update, dict) else None
                    if update_kind is None or update_kind == "agent_message_chunk":
                        content = update.get("content", {}) if isinstance(update, dict) else {}
                        if isinstance(content, dict) and isinstance(content.get("text"), str):
                            text_piece = content["text"]
                            if chunks_bytes < _MAX_CAPTURE_BYTES:
                                remaining_chars = _MAX_CAPTURE_BYTES - chunks_bytes
                                piece_bytes = text_piece.encode("utf-8", errors="replace")
                                if len(piece_bytes) <= remaining_chars:
                                    chunks.append(text_piece)
                                    chunks_bytes += len(piece_bytes)
                                else:
                                    chunks.append(piece_bytes[:remaining_chars].decode("utf-8", errors="ignore"))
                                    chunks_bytes = _MAX_CAPTURE_BYTES
                elif method in ("request_permission", "session/request_permission") and "id" in msg:
                    params = msg.get("params", {})
                    options = params.get("options") if isinstance(params, dict) else None
                    tool_call = params.get("toolCall") if isinstance(params, dict) else None
                    outcome = _select_acp_permission_outcome(
                        options,
                        read_only=request.read_only,
                        tool_call=tool_call,
                    )
                    if not _send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}}):
                        return None
                elif (
                    isinstance(method, str)
                    and "id" in msg
                    and not _send(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {"code": -32601, "message": f"Method not found: {method}"},
                        }
                    )
                ):
                    return None

        timed_out = False
        exit_code = 1
        session_id: str | None = None
        prompt_resp: dict[str, Any] | None = None
        try:
            sent_init = _send(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": 1,
                        "clientCapabilities": {},
                        "clientInfo": {"name": "eidos-factory", "version": "0.1.0"},
                    },
                }
            )
            init_resp = _read_until_response(1) if sent_init else None
            if init_resp is None or "error" in init_resp:
                timed_out = init_resp is None and time.monotonic() >= deadline
                exit_code = 124 if timed_out else 1
            else:
                sent_new = _send(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "session/new",
                        "params": {"cwd": session_cwd or str(request.workspace), "mcpServers": []},
                    }
                )
                session_resp = _read_until_response(2) if sent_new else None
                result_obj = session_resp.get("result") if isinstance(session_resp, dict) else None
                raw_sid = result_obj.get("sessionId") if isinstance(result_obj, dict) else None
                if not isinstance(raw_sid, str) or not raw_sid:
                    timed_out = session_resp is None and time.monotonic() >= deadline
                    exit_code = 124 if timed_out else 1
                else:
                    session_id = raw_sid
                    sent_prompt = _send(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "session/prompt",
                            "params": {
                                "sessionId": session_id,
                                "prompt": [{"type": "text", "text": request.prompt}],
                            },
                        }
                    )
                    prompt_resp = _read_until_response(3) if sent_prompt else None
                    if prompt_resp is None:
                        timed_out = time.monotonic() >= deadline
                        if timed_out:
                            _send(
                                {
                                    "jsonrpc": "2.0",
                                    "method": "session/cancel",
                                    "params": {"sessionId": session_id},
                                },
                                write_timeout=0.5,
                            )
                            exit_code = 124
                    elif "error" in prompt_resp:
                        exit_code = 1
                    else:
                        prompt_result = prompt_resp.get("result")
                        stop_reason = (
                            str(prompt_result.get("stopReason", "")).strip().lower()
                            if isinstance(prompt_result, dict)
                            else ""
                        )
                        exit_code = 0 if stop_reason in _ACP_SUCCESS_STOP_REASONS else 1
            if timed_out and callable(on_timeout):
                with contextlib.suppress(Exception):
                    on_timeout()
        finally:
            with contextlib.suppress(OSError):
                stdin.close()
            _terminate_process_group(proc)
            # Bounded non-blocking drain of any buffered stderr bytes without risking grandchild FD hangs.
            if not stderr_eof:
                with contextlib.suppress(Exception):
                    for key, _ in selector.select(timeout=0.05):
                        if key.data == "stderr":
                            _drain_stderr_nonblocking()
            with contextlib.suppress(Exception):
                selector.close()
            with contextlib.suppress(OSError):
                stdout.close()
            with contextlib.suppress(OSError):
                stderr.close()

        duration = max(0.0, time.monotonic() - start)
        stdout_text = "".join(chunks) if chunks else "\n".join(transcript)
        usage_blob = "\n".join(transcript)
        return AdapterResult(
            harness=self.name,
            provider=request.provider,
            model=request.model,
            mode="acp",
            exit_code=exit_code,
            timed_out=timed_out,
            stdout=stdout_text,
            stderr=stderr_buf.decode("utf-8", errors="replace"),
            duration_seconds=duration,
            command=cmd,
            usage=parse_goose_usage(usage_blob),
        )
