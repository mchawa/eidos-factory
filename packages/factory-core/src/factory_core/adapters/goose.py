"""Goose (aaif-goose/goose, Apache-2.0) ACP-only stdio harness adapter."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from factory_core.adapters.acp import parse_acp_usage, run_acp_process
from factory_core.adapters.base import AdapterRequest, AdapterResult, AdapterUsage
from factory_core.config.schema import validate_sandbox_env_key

_SAFE_BASE_ENV_KEYS: tuple[str, ...] = ("PATH", "TMPDIR", "LANG", "TERM")


def parse_goose_usage(stdout: str) -> AdapterUsage:
    """Extract token counts from Goose ACP/JSON-lines output (alias over shared parse_acp_usage)."""
    in_tok, out_tok = parse_acp_usage(stdout)
    return AdapterUsage(input_tokens=in_tok, output_tokens=out_tok)


def _forward_declared_secrets(
    env: dict[str, str],
    request: AdapterRequest,
    host_env: Mapping[str, str],
    *,
    mirror_google_key: bool = False,
) -> None:
    if request.api_key_env in host_env:
        key_val = host_env[request.api_key_env].strip()
        if "\x00" in key_val or "\n" in key_val or "\r" in key_val:
            raise ValueError(f"Invalid control character in API key env value for '{request.api_key_env}'.")
        if key_val:
            env[request.api_key_env] = key_val
            if (
                mirror_google_key
                and request.provider.strip().lower() == "google"
                and request.api_key_env == "GEMINI_API_KEY"
            ):
                env["GOOGLE_API_KEY"] = key_val
    for srv in request.mcp_servers:
        if srv.auth_token_env:
            validate_sandbox_env_key(srv.auth_token_env, allow_api_key=True)
            if srv.auth_token_env in host_env:
                tok_val = host_env[srv.auth_token_env].strip()
                if "\x00" in tok_val or "\n" in tok_val or "\r" in tok_val:
                    raise ValueError(f"Invalid control character in MCP secret env value for '{srv.auth_token_env}'.")
                if tok_val:
                    env[srv.auth_token_env] = tok_val


class GooseAdapter:
    """Adapter invoking aaif-goose/goose exclusively via ACP JSON-RPC 2.0 stdio (goose acp)."""

    name: str = "goose"

    def __init__(self, binary: str = "goose") -> None:
        self.binary = binary

    def build_command(self, request: AdapterRequest) -> list[str]:
        """Build argv for goose acp (never shell strings)."""
        return [self.binary, "acp"]

    def build_env(self, request: AdapterRequest, host_env: Mapping[str, str]) -> dict[str, str]:
        """Build a minimal env forwarding only safe base keys, GOOSE_*, api_key_env, and declared MCP secret keys."""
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
        _forward_declared_secrets(env, request, host_env, mirror_google_key=True)
        return env

    def run(self, request: AdapterRequest, host_env: Mapping[str, str] | None = None) -> AdapterResult:
        """Execute goose acp locally with shell=False, isolated HOME, and deny-by-default tool/MCP gating."""
        effective_host_env = os.environ if host_env is None else host_env
        cmd = self.build_command(request)
        env = self.build_env(request, effective_host_env)
        isolated_home = Path(tempfile.mkdtemp(prefix="eidos-goose-home-"))
        os.chmod(isolated_home, 0o700)
        env["HOME"] = str(isolated_home)
        env.setdefault("TMPDIR", str(isolated_home))
        try:
            return self.run_acp_process(request, cmd, env, cwd=request.workspace)
        finally:
            shutil.rmtree(isolated_home, ignore_errors=True)

    def run_acp_process(
        self,
        request: AdapterRequest,
        cmd: list[str],
        env: dict[str, str],
        *,
        cwd: Path | None = None,
        session_cwd: str | None = None,
        secret_env: Mapping[str, str] | None = None,
        on_timeout: Any = None,
        cancel_event: Any = None,
    ) -> AdapterResult:
        """Delegate ACP stdio execution to shared acp.run_acp_process."""
        mcp_dicts = [srv.model_dump(mode="json") for srv in request.mcp_servers]
        outcome = run_acp_process(
            cmd=cmd,
            env=env,
            prompt=request.prompt,
            timeout_seconds=request.timeout_seconds,
            read_only=request.read_only,
            allowed_builtins=request.allowed_builtins,
            allowed_tool_kinds=request.allowed_tool_kinds,
            mcp_servers=mcp_dicts,
            secret_env=secret_env,
            secret_env_keys=(request.api_key_env, "GOOGLE_API_KEY")
            if request.api_key_env == "GEMINI_API_KEY"
            else (request.api_key_env,),
            cwd=cwd,
            session_cwd=session_cwd or str(request.workspace),
            on_timeout=on_timeout,
            cancel_event=cancel_event,
        )
        return AdapterResult(
            harness=self.name,
            provider=request.provider,
            model=request.model,
            mode="acp",
            exit_code=outcome.exit_code,
            timed_out=outcome.timed_out,
            stdout=outcome.stdout,
            stderr=outcome.stderr,
            duration_seconds=outcome.duration_seconds,
            command=cmd,
            usage=AdapterUsage(input_tokens=outcome.input_tokens, output_tokens=outcome.output_tokens),
        )
