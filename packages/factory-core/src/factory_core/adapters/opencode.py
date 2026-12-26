"""OpenCode (anomalyco/opencode, MIT, v2.6.7) ACP-only stdio harness adapter."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import orjson

from factory_core.adapters.acp import run_acp_process
from factory_core.adapters.base import AdapterRequest, AdapterResult, AdapterUsage
from factory_core.adapters.goose import _SAFE_BASE_ENV_KEYS, _forward_declared_secrets
from factory_core.config.schema import validate_sandbox_env_key


def _build_opencode_config_json(request: AdapterRequest) -> str:
    """Emit inline OPENCODE_CONFIG_CONTENT with env-var references only (never raw secrets)."""
    mcp_map: dict[str, Any] = {}
    for srv in request.mcp_servers:
        entry: dict[str, Any] = {
            "type": "remote",
            "url": srv.url,
            "enabled": True,
        }
        if srv.auth_header_name and srv.auth_token_env:
            entry["headers"] = {srv.auth_header_name: f"{{env:{srv.auth_token_env}}}"}
        mcp_map[srv.slug] = entry

    cfg: dict[str, Any] = {
        "model": f"{request.provider}/{request.model}",
        "autoupdate": False,
        "share": "disabled",
        "permission": {"*": "ask"},
        "mcp": mcp_map,
    }
    return orjson.dumps(cfg).decode("utf-8")


class OpenCodeAdapter:
    """Adapter invoking anomalyco/opencode exclusively via ACP JSON-RPC 2.0 stdio (opencode acp)."""

    name: str = "opencode"

    def __init__(self, binary: str = "opencode") -> None:
        self.binary = binary

    def build_command(self, request: AdapterRequest) -> list[str]:
        """Build argv for opencode acp (never shell strings)."""
        return [self.binary, "acp"]

    def build_env(self, request: AdapterRequest, host_env: Mapping[str, str]) -> dict[str, str]:
        """Build a minimal env forwarding safe base keys, OPENCODE_CONFIG_CONTENT, api_key_env, and MCP secrets."""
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

        env["OPENCODE_CONFIG_CONTENT"] = _build_opencode_config_json(request)
        env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
        _forward_declared_secrets(env, request, host_env, mirror_google_key=False)
        return env

    def run(self, request: AdapterRequest, host_env: Mapping[str, str] | None = None) -> AdapterResult:
        """Execute opencode acp locally with shell=False, isolated HOME/XDG dirs, and deny-by-default gating."""
        effective_host_env = os.environ if host_env is None else host_env
        cmd = self.build_command(request)
        env = self.build_env(request, effective_host_env)
        isolated_home = Path(tempfile.mkdtemp(prefix="eidos-opencode-home-"))
        os.chmod(isolated_home, 0o700)
        env["HOME"] = str(isolated_home)
        env["XDG_CONFIG_HOME"] = str(isolated_home / ".config")
        env["XDG_DATA_HOME"] = str(isolated_home / ".local/share")
        env["XDG_CACHE_HOME"] = str(isolated_home / ".cache")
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
            secret_env_keys=(request.api_key_env,),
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
