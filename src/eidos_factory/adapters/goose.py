"""Goose (aaif-goose/goose, Apache-2.0) CLI and ACP stdio harness adapter."""

from __future__ import annotations

import contextlib
import json
import os
import select
import subprocess
import time
from collections.abc import Mapping
from typing import Any

from eidos_factory.adapters.base import AdapterRequest, AdapterResult, AdapterUsage

_SAFE_BASE_ENV_KEYS: tuple[str, ...] = ("PATH", "HOME", "TMPDIR", "LANG", "TERM")
_FORBIDDEN_EXTRA_ENV_KEYS: frozenset[str] = frozenset(
    {
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITLAB_TOKEN",
        "GL_TOKEN",
        "SSH_AUTH_SOCK",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    }
)


def parse_goose_usage(stdout: str) -> AdapterUsage:
    """Best-effort extraction of token counts from Goose JSON or JSON-lines output."""
    input_tokens: int | None = None
    output_tokens: int | None = None

    candidates: list[dict[str, Any]] = []
    stripped = stdout.strip()
    if not stripped:
        return AdapterUsage()

    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            candidates.append(parsed)
    except json.JSONDecodeError:
        for line in stripped.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                candidates.append(item)

    for obj in candidates:
        raw_usage = obj.get("usage")
        usage_obj: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else obj
        for key in ("input_tokens", "inputTokens", "prompt_tokens"):
            val = usage_obj.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                input_tokens = val
        for key in ("output_tokens", "outputTokens", "completion_tokens"):
            val = usage_obj.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                output_tokens = val

    return AdapterUsage(input_tokens=input_tokens, output_tokens=output_tokens)


def _select_acp_permission_outcome(options: Any, *, read_only: bool) -> dict[str, Any]:
    """Select an ACP request_permission response honoring read_only mode."""
    if read_only:
        if isinstance(options, list):
            for opt in options:
                if isinstance(opt, dict) and str(opt.get("kind", "")).startswith("reject"):
                    option_id = opt.get("optionId")
                    if isinstance(option_id, str):
                        return {"outcome": "selected", "optionId": option_id}
        return {"outcome": "cancelled"}

    if isinstance(options, list):
        for preferred in ("allow_once", "allow_always"):
            for opt in options:
                if isinstance(opt, dict) and opt.get("kind") == preferred:
                    option_id = opt.get("optionId")
                    if isinstance(option_id, str):
                        return {"outcome": "selected", "optionId": option_id}
    return {"outcome": "cancelled"}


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
            "-t",
            request.prompt,
        ]

    def build_env(self, request: AdapterRequest, host_env: Mapping[str, str]) -> dict[str, str]:
        """Build a minimal env forwarding only safe baseline keys, GOOSE_*, and request.api_key_env."""
        env: dict[str, str] = {}
        for key in _SAFE_BASE_ENV_KEYS:
            if key in host_env:
                env[key] = host_env[key]

        for key, value in request.extra_env.items():
            if key in _FORBIDDEN_EXTRA_ENV_KEYS:
                raise ValueError(f"Forbidden credential environment variable in extra_env: {key}")
            env[key] = value

        env["GOOSE_PROVIDER"] = request.provider
        env["GOOSE_MODEL"] = request.model
        env["GOOSE_MAX_TURNS"] = str(request.max_turns)
        env["GOOSE_DISABLE_KEYRING"] = "1"
        env["GOOSE_MODE"] = "smart_approve" if request.read_only else "auto"

        if request.api_key_env in host_env:
            env[request.api_key_env] = host_env[request.api_key_env]

        return env

    def run(self, request: AdapterRequest, host_env: Mapping[str, str] | None = None) -> AdapterResult:
        """Execute Goose locally (CLI JSON or ACP stdio) with shell=False and timeout control."""
        effective_host_env = os.environ if host_env is None else host_env
        cmd = self.build_command(request)
        env = self.build_env(request, effective_host_env)
        if request.mode == "acp":
            return self._run_acp(request, cmd, env)
        return self._run_cli(request, cmd, env)

    def _run_cli(self, request: AdapterRequest, cmd: list[str], env: dict[str, str]) -> AdapterResult:
        start = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=request.workspace,
                env=env,
                capture_output=True,
                text=True,
                timeout=request.timeout_seconds,
                shell=False,
                check=False,
            )
            duration = max(0.0, time.monotonic() - start)
            return AdapterResult(
                harness=self.name,
                provider=request.provider,
                model=request.model,
                mode="cli",
                exit_code=proc.returncode,
                timed_out=False,
                stdout=proc.stdout,
                stderr=proc.stderr,
                duration_seconds=duration,
                command=cmd,
                usage=parse_goose_usage(proc.stdout),
            )
        except subprocess.TimeoutExpired as exc:
            duration = max(0.0, time.monotonic() - start)
            stdout = (
                exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            )
            stderr = (
                exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            )
            return AdapterResult(
                harness=self.name,
                provider=request.provider,
                model=request.model,
                mode="cli",
                exit_code=124,
                timed_out=True,
                stdout=stdout,
                stderr=stderr,
                duration_seconds=duration,
                command=cmd,
            )

    def _run_acp(self, request: AdapterRequest, cmd: list[str], env: dict[str, str]) -> AdapterResult:
        """Drive goose acp via minimal JSON-RPC 2.0 over stdio."""
        start = time.monotonic()
        deadline = start + request.timeout_seconds
        chunks: list[str] = []
        transcript: list[str] = []

        proc = subprocess.Popen(
            cmd,
            cwd=request.workspace,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            shell=False,
        )
        stdin = proc.stdin
        stdout = proc.stdout
        stderr = proc.stderr
        assert stdin is not None and stdout is not None and stderr is not None
        stdout_fd = stdout.fileno()
        pending = bytearray()

        def _send(payload: dict[str, Any]) -> None:
            raw = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
            stdin.write(raw)
            stdin.flush()

        def _readline_with_deadline() -> str | None:
            while True:
                nl = pending.find(b"\n")
                if nl != -1:
                    raw_line = bytes(pending[: nl + 1])
                    del pending[: nl + 1]
                    return raw_line.decode("utf-8", errors="replace")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                ready, _, _ = select.select([stdout_fd], [], [], remaining)
                if not ready:
                    return None
                chunk = os.read(stdout_fd, 65536)
                if not chunk:
                    if pending:
                        raw_line = bytes(pending)
                        pending.clear()
                        return raw_line.decode("utf-8", errors="replace")
                    return None
                pending.extend(chunk)

        def _read_until_response(req_id: int) -> dict[str, Any] | None:
            while True:
                line = _readline_with_deadline()
                if line is None:
                    return None
                transcript.append(line.rstrip("\r\n"))
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("id") == req_id and ("result" in msg or "error" in msg):
                    return msg
                method = msg.get("method")
                if method == "session/update":
                    params = msg.get("params", {})
                    update = params.get("update", {}) if isinstance(params, dict) else {}
                    content = update.get("content", {}) if isinstance(update, dict) else {}
                    if isinstance(content, dict) and isinstance(content.get("text"), str):
                        chunks.append(content["text"])
                elif method in ("request_permission", "session/request_permission") and "id" in msg:
                    params = msg.get("params", {})
                    options = params.get("options") if isinstance(params, dict) else None
                    outcome = _select_acp_permission_outcome(options, read_only=request.read_only)
                    _send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})

        timed_out = False
        exit_code = 1
        session_id: str | None = None
        try:
            _send(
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
            init_resp = _read_until_response(1)
            if init_resp is None or "error" in init_resp:
                timed_out = init_resp is None and time.monotonic() >= deadline
                exit_code = 124 if timed_out else 1
            else:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "session/new",
                        "params": {"cwd": str(request.workspace), "mcpServers": []},
                    }
                )
                session_resp = _read_until_response(2)
                result_obj = session_resp.get("result") if isinstance(session_resp, dict) else None
                raw_sid = result_obj.get("sessionId") if isinstance(result_obj, dict) else None
                if not isinstance(raw_sid, str) or not raw_sid:
                    timed_out = session_resp is None and time.monotonic() >= deadline
                    exit_code = 124 if timed_out else 1
                else:
                    session_id = raw_sid
                    _send(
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
                    prompt_resp = _read_until_response(3)
                    if prompt_resp is None:
                        timed_out = time.monotonic() >= deadline
                        if timed_out:
                            with contextlib.suppress(BrokenPipeError, OSError):
                                _send(
                                    {
                                        "jsonrpc": "2.0",
                                        "method": "session/cancel",
                                        "params": {"sessionId": session_id},
                                    }
                                )
                            exit_code = 124
                    elif "error" in prompt_resp:
                        exit_code = 1
                    else:
                        exit_code = 0
        finally:
            if proc.stdin and not proc.stdin.closed:
                with contextlib.suppress(OSError):
                    proc.stdin.close()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            try:
                remaining_stderr = stderr.read().decode("utf-8", errors="replace")
            except OSError:
                remaining_stderr = ""

        duration = max(0.0, time.monotonic() - start)
        stdout_text = "".join(chunks) if chunks else "\n".join(transcript)
        return AdapterResult(
            harness=self.name,
            provider=request.provider,
            model=request.model,
            mode="acp",
            exit_code=exit_code,
            timed_out=timed_out,
            stdout=stdout_text,
            stderr=remaining_stderr,
            duration_seconds=duration,
            command=cmd,
        )
