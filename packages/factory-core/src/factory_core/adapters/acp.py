"""Self-contained ACP JSON-RPC 2.0 stdio driver (stdlib + orjson only; zero factory_core imports).

This module is copied verbatim into apps/worker/Dockerfile.sandbox as /opt/eidos/bin/eidos_acp_runner.py
so both local/Docker runners and hardened Kubernetes sandbox Jobs share one identical ACP implementation.
"""

from __future__ import annotations

import contextlib
import os
import selectors
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson

_MAX_CAPTURE_BYTES = 4 * 1024 * 1024
_READ_ONLY_DENIED_KINDS: frozenset[str] = frozenset({"edit", "delete", "move", "execute", "fetch"})
_READ_ONLY_ALLOWED_KINDS: frozenset[str] = frozenset({"read", "search", "list"})
_ACP_SUCCESS_STOP_REASONS: frozenset[str] = frozenset({"end_turn"})
_FORBIDDEN_MCP_HEADERS: frozenset[str] = frozenset(
    {"host", "content-length", "transfer-encoding", "connection", "proxy-authorization", "te", "trailer", "upgrade"}
)


def _redact_secrets(text: str, secret_values: Sequence[str]) -> str:
    """Redact non-empty secret values (longest first) from ACP stdout/stderr."""
    if not text or not secret_values:
        return text
    redacted = text
    for val in sorted({v for v in secret_values if v and len(v) >= 4}, key=len, reverse=True):
        redacted = redacted.replace(val, "[REDACTED]")
    return redacted


@dataclass(frozen=True, slots=True)
class AcpRunOutcome:
    """Raw outcome produced by run_acp_process (decoupled from factory_core Pydantic models)."""

    exit_code: int
    timed_out: bool
    stdout: str
    stderr: str
    duration_seconds: float
    input_tokens: int | None
    output_tokens: int | None


def parse_acp_usage(stdout: str) -> tuple[int | None, int | None]:
    """Best-effort extraction of (input_tokens, output_tokens) from ACP/JSON-lines output."""
    input_tokens: int | None = None
    output_tokens: int | None = None
    stripped = stdout.strip()
    if not stripped:
        return (None, None)

    candidates: list[dict[str, Any]] = []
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

    return (input_tokens, output_tokens)


def build_acp_mcp_servers_payload(
    mcp_servers: Sequence[Mapping[str, Any]],
    *,
    secret_env: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Build ACP session/new mcpServers entries (HTTP-only) resolving only declared auth_token_env keys."""
    payload: list[dict[str, Any]] = []
    for srv in mcp_servers:
        slug = str(srv.get("slug") or "").strip()
        transport = str(srv.get("transport") or "").strip()
        url = str(srv.get("url") or "").strip()
        if not slug or transport not in ("streamable_http", "sse") or not url:
            raise ValueError("Invalid MCP server spec for ACP session/new (HTTP-only transport required).")
        acp_type = "http" if transport == "streamable_http" else "sse"
        headers: list[dict[str, str]] = []
        auth_header = srv.get("auth_header_name")
        auth_token_env = srv.get("auth_token_env")
        if isinstance(auth_header, str) and auth_header.strip() and isinstance(auth_token_env, str):
            header_name = auth_header.strip()
            if "\x00" in header_name or "\n" in header_name or "\r" in header_name:
                raise ValueError(f"Invalid control character in MCP auth_header_name '{header_name}'.")
            if header_name.lower() in _FORBIDDEN_MCP_HEADERS:
                raise ValueError(f"Forbidden HTTP header '{header_name}' for MCP server '{slug}'.")
            env_key = auth_token_env.strip()
            secret_val = secret_env.get(env_key, "").strip()
            if "\x00" in secret_val or "\n" in secret_val or "\r" in secret_val:
                raise ValueError(f"Invalid control character in MCP secret env '{env_key}'.")
            if secret_val:
                headers.append({"name": header_name, "value": secret_val})
        entry: dict[str, Any] = {
            "name": slug,
            "type": acp_type,
            "url": url,
            "headers": headers,
        }
        payload.append(entry)
    return payload


def _extract_tool_name(tool_call: Mapping[str, Any]) -> str | None:
    """Return canonical lowercased tool name, or None if missing or name/toolName disagree."""
    raw_name = tool_call.get("name")
    raw_alt = tool_call.get("toolName")
    name_str = raw_name.strip() if isinstance(raw_name, str) else ""
    alt_str = raw_alt.strip() if isinstance(raw_alt, str) else ""
    if (raw_name is not None and not isinstance(raw_name, str)) or (
        raw_alt is not None and not isinstance(raw_alt, str)
    ):
        return None
    if name_str and alt_str and name_str.lower() != alt_str.lower():
        return None
    chosen = name_str or alt_str
    return chosen if chosen else None


def _extract_mcp_target(
    tool_call: Mapping[str, Any],
    attached_slugs: set[str],
) -> tuple[str, str] | None:
    """Return (mcp_slug, tool_name) when toolCall targets an MCP tool; None for built-in tools.

    Fails closed by returning ("__invalid__", "") on non-string or conflicting metadata.
    """
    raw_name = _extract_tool_name(tool_call)
    if raw_name is None:
        return ("__invalid__", "")

    raw_meta = tool_call.get("_meta")
    raw_legacy_meta = tool_call.get("meta")
    if (raw_meta is not None and not isinstance(raw_meta, Mapping)) or (
        raw_legacy_meta is not None and not isinstance(raw_legacy_meta, Mapping)
    ):
        return ("__invalid__", "")
    meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
    alt_meta: Mapping[str, Any] = raw_legacy_meta if isinstance(raw_legacy_meta, Mapping) else {}

    seen_servers: set[str] = set()
    for candidate in (
        tool_call.get("mcpServer"),
        meta.get("mcpServer"),
        meta.get("server"),
        alt_meta.get("mcpServer"),
        alt_meta.get("server"),
    ):
        if candidate is None:
            continue
        if not isinstance(candidate, str) or not candidate.strip():
            return ("__invalid__", "")
        seen_servers.add(candidate.strip().lower())
    if len(seen_servers) > 1:
        return ("__invalid__", "")
    if len(seen_servers) == 1:
        return (next(iter(seen_servers)), raw_name.lower())

    for sep in ("__", ":", "/"):
        if sep in raw_name:
            prefix, _, remainder = raw_name.partition(sep)
            norm_prefix = prefix.strip().lower()
            if norm_prefix in attached_slugs:
                return (norm_prefix, remainder.strip().lower())
            # Treat any name containing '__' or ':' (even empty prefix like '__foo') as MCP (fail closed).
            if sep in ("__", ":"):
                return (norm_prefix or "__invalid__", remainder.strip().lower())
    return None


def _reject_or_cancel(options: Any) -> dict[str, Any]:
    if isinstance(options, list):
        for opt in options:
            if isinstance(opt, dict) and str(opt.get("kind", "")).startswith("reject"):
                option_id = opt.get("optionId")
                if isinstance(option_id, str):
                    return {"outcome": "selected", "optionId": option_id}
    return {"outcome": "cancelled"}


def select_acp_permission_outcome(
    options: Any,
    *,
    read_only: bool,
    tool_call: Any = None,
    allowed_builtins: Sequence[str] = (),
    allowed_tool_kinds: Sequence[str] = (),
    mcp_servers: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Hard deny-by-default ACP request_permission gate for built-ins and HTTP MCP tools."""
    if not isinstance(tool_call, Mapping):
        return _reject_or_cancel(options)

    mcp_allow_by_slug: dict[str, set[str]] = {}
    for srv in mcp_servers:
        slug = str(srv.get("slug") or "").strip().lower()
        if slug:
            mcp_allow_by_slug[slug] = {
                str(t).strip().lower() for t in (srv.get("allowed_tools") or ()) if str(t).strip()
            }

    mcp_target = _extract_mcp_target(tool_call, set(mcp_allow_by_slug))
    kind = str(tool_call.get("kind") or "").strip().lower()
    norm_kinds = {str(k).strip().lower() for k in allowed_tool_kinds if str(k).strip()}
    allow = False
    if mcp_target is not None:
        server_slug, tool_name = mcp_target
        allowed_for_server = mcp_allow_by_slug.get(server_slug)
        if allowed_for_server is not None and tool_name and tool_name in allowed_for_server and kind:
            read_only_ok = (not read_only) or (kind not in _READ_ONLY_DENIED_KINDS and kind in _READ_ONLY_ALLOWED_KINDS)
            kind_ok = (not norm_kinds) or (kind in norm_kinds)
            allow = read_only_ok and kind_ok
    else:
        extracted_name = _extract_tool_name(tool_call)
        name = extracted_name.lower() if extracted_name else ""
        norm_builtins = {str(b).strip().lower() for b in allowed_builtins if str(b).strip()}
        if (
            kind
            and name
            and kind in norm_kinds
            and name in norm_builtins
            and not (read_only and kind in _READ_ONLY_DENIED_KINDS)
        ):
            allow = True

    if not allow:
        return _reject_or_cancel(options)

    preferred_kinds: tuple[str, ...] = ("allow_once",) if read_only else ("allow_once", "allow_always")
    if isinstance(options, list):
        for preferred in preferred_kinds:
            for opt in options:
                if isinstance(opt, dict) and opt.get("kind") == preferred:
                    option_id = opt.get("optionId")
                    if isinstance(option_id, str):
                        return {"outcome": "selected", "optionId": option_id}
    return {"outcome": "cancelled"}


def _terminate_process_group(proc: subprocess.Popen[bytes]) -> None:
    already_exited = proc.poll() is not None
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    if not already_exited:
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    if not already_exited:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)


def run_acp_process(
    *,
    cmd: Sequence[str],
    env: Mapping[str, str],
    prompt: str,
    timeout_seconds: int,
    read_only: bool,
    allowed_builtins: Sequence[str] = (),
    allowed_tool_kinds: Sequence[str] = (),
    mcp_servers: Sequence[Mapping[str, Any]] = (),
    secret_env: Mapping[str, str] | None = None,
    secret_env_keys: Sequence[str] = (),
    cwd: Path | None = None,
    session_cwd: str = "/workspace",
    on_timeout: Any = None,
    cancel_event: Any = None,
) -> AcpRunOutcome:
    """Drive an ACP JSON-RPC 2.0 stdio process deadlock-free with deny-by-default tool/MCP gating."""
    start = time.monotonic()
    deadline = start + timeout_seconds
    chunks: list[str] = []
    chunks_bytes = 0
    transcript: list[str] = []
    transcript_bytes = 0
    stderr_buf = bytearray()
    effective_secret_env = env if secret_env is None else secret_env
    acp_mcp_payload = build_acp_mcp_servers_payload(mcp_servers, secret_env=effective_secret_env)
    redact_values: list[str] = []
    for srv in mcp_servers:
        env_key = srv.get("auth_token_env")
        if isinstance(env_key, str) and env_key.strip():
            val = effective_secret_env.get(env_key.strip(), "").strip()
            if val:
                redact_values.append(val)
    for k in secret_env_keys:
        if isinstance(k, str) and k.strip():
            val = effective_secret_env.get(k.strip(), "").strip()
            if val:
                redact_values.append(val)

    if cancel_event is not None and cancel_event.is_set():
        return AcpRunOutcome(
            exit_code=130,
            timed_out=False,
            stdout="",
            stderr="Cancelled before ACP launch.",
            duration_seconds=0.0,
            input_tokens=None,
            output_tokens=None,
        )

    proc = subprocess.Popen(
        list(cmd),
        cwd=cwd,
        env=dict(env),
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
                if cancel_event is not None and cancel_event.is_set():
                    return False
                remaining = write_deadline - time.monotonic()
                if remaining <= 0 or ready_overflow:
                    return False
                events = selector.select(timeout=min(remaining, 0.25) if cancel_event is not None else remaining)
                if not events:
                    if cancel_event is not None and time.monotonic() < write_deadline:
                        continue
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
            if cancel_event is not None and cancel_event.is_set():
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            events = selector.select(timeout=min(remaining, 0.25) if cancel_event is not None else remaining)
            if not events:
                if cancel_event is not None and time.monotonic() < deadline:
                    continue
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
            if not isinstance(msg.get("id"), bool) and msg.get("id") == req_id and ("result" in msg or "error" in msg):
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
                outcome = select_acp_permission_outcome(
                    options,
                    read_only=read_only,
                    tool_call=tool_call,
                    allowed_builtins=allowed_builtins,
                    allowed_tool_kinds=allowed_tool_kinds,
                    mcp_servers=mcp_servers,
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
    try:
        sent_init = _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "eidos-factory", "version": "0.2.0"},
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
                    "params": {"cwd": session_cwd, "mcpServers": acp_mcp_payload},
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
                            "prompt": [{"type": "text", "text": prompt}],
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
        cancelled = cancel_event is not None and cancel_event.is_set()
        if cancelled and exit_code != 0 and not timed_out:
            exit_code = 130
        if (timed_out or cancelled) and callable(on_timeout):
            with contextlib.suppress(Exception):
                on_timeout()
    finally:
        with contextlib.suppress(OSError):
            stdin.close()
        _terminate_process_group(proc)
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
    in_tok, out_tok = parse_acp_usage("\n".join(transcript))
    return AcpRunOutcome(
        exit_code=exit_code,
        timed_out=timed_out,
        stdout=_redact_secrets(stdout_text, redact_values),
        stderr=_redact_secrets(stderr_buf.decode("utf-8", errors="replace"), redact_values),
        duration_seconds=duration,
        input_tokens=in_tok,
        output_tokens=out_tok,
    )


def _main(argv: Sequence[str]) -> int:
    """Standalone K8s sandbox entrypoint: python3 /opt/eidos/bin/eidos_acp_runner.py /acp-req/request.json."""
    if len(argv) != 2:
        sys.stderr.write("Usage: eidos_acp_runner.py <request.json>\n")
        return 2
    req_path = Path(argv[1])
    raw = req_path.read_bytes()
    if len(raw) > 1024 * 1024:
        sys.stderr.write("ACP request config exceeds 1 MiB limit.\n")
        return 2
    cfg = orjson.loads(raw)
    if not isinstance(cfg, dict):
        sys.stderr.write("ACP request config must be a JSON object.\n")
        return 2
    cmd = cfg.get("command")
    prompt = cfg.get("prompt")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
        sys.stderr.write("ACP request 'command' must be a non-empty list of strings.\n")
        return 2
    if not isinstance(prompt, str) or not prompt:
        sys.stderr.write("ACP request 'prompt' must be a non-empty string.\n")
        return 2
    session_cwd = str(cfg.get("session_cwd") or "/workspace")
    outcome = run_acp_process(
        cmd=cmd,
        env=os.environ,
        prompt=prompt,
        timeout_seconds=int(cfg.get("timeout_seconds", 1800)),
        read_only=bool(cfg.get("read_only", False)),
        allowed_builtins=tuple(cfg.get("allowed_builtins") or ()),
        allowed_tool_kinds=tuple(cfg.get("allowed_tool_kinds") or ()),
        mcp_servers=tuple(cfg.get("mcp_servers") or ()),
        secret_env=os.environ,
        secret_env_keys=tuple(cfg.get("secret_env_keys") or ()),
        cwd=Path(session_cwd),
        session_cwd=session_cwd,
    )
    if outcome.stdout:
        sys.stdout.write(outcome.stdout)
    if outcome.stderr:
        sys.stderr.write(outcome.stderr)
    return outcome.exit_code


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
