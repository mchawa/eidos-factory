"""Protocol and Pydantic models for ACP-only headless coding-agent harness adapters."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from factory_core.config.schema import validate_sandbox_env_key
from factory_core.contracts.mcp import McpTransport, validate_mcp_url

_HEADER_NAME_RE = re.compile(r"\A[A-Za-z0-9-]{1,64}\Z")
_FORBIDDEN_AUTH_HEADERS: frozenset[str] = frozenset(
    {"host", "content-length", "transfer-encoding", "connection", "content-type", "proxy-authorization"}
)
_SLUG_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,63}\Z")


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class McpServerSpec(_StrictModel):
    """HTTP-only MCP server descriptor passed into ACP session/new (env-var names only; never raw secrets)."""

    slug: str = Field(min_length=1, max_length=64)
    transport: McpTransport
    url: str = Field(min_length=1)
    allow_private_host: bool = False
    auth_header_name: str | None = None
    auth_token_env: str | None = None
    allowed_tools: tuple[str, ...] = ()

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        norm = value.strip().lower()
        if not _SLUG_RE.fullmatch(norm):
            raise ValueError(f"Invalid MCP slug '{value}'.")
        return norm

    @field_validator("auth_header_name")
    @classmethod
    def _validate_header(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _HEADER_NAME_RE.fullmatch(cleaned) or cleaned.lower() in _FORBIDDEN_AUTH_HEADERS:
            raise ValueError(f"Forbidden or invalid MCP auth_header_name: '{value}'.")
        return cleaned

    @field_validator("auth_token_env")
    @classmethod
    def _validate_token_env(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_sandbox_env_key(value, allow_api_key=True)

    @model_validator(mode="after")
    def _validate_url(self) -> McpServerSpec:
        self.url = validate_mcp_url(
            self.url,
            transport=self.transport,
            allow_private_host=self.allow_private_host,
            allow_loopback=False,
        )
        return self


class AdapterUsage(_StrictModel):
    """Optional token-usage metrics parsed from harness output."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class AdapterRequest(_StrictModel):
    """Normalized ACP-only invocation contract passed to any harness adapter."""

    prompt: str = Field(min_length=1)
    workspace: Path
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    api_key_env: str = Field(min_length=1)
    max_turns: int = Field(default=40, ge=1, le=500)
    max_tool_repetitions: int = Field(default=6, ge=1, le=100)
    timeout_seconds: int = Field(default=1800, ge=1, le=86400)
    read_only: bool = False
    mode: Literal["acp"] = "acp"
    allowed_builtins: tuple[str, ...] = ()
    allowed_tool_kinds: tuple[str, ...] = ()
    mcp_servers: tuple[McpServerSpec, ...] = ()
    extra_env: dict[str, str] = Field(default_factory=dict)

    @field_validator("api_key_env")
    @classmethod
    def _validate_api_key_env(cls, value: str) -> str:
        return validate_sandbox_env_key(value, allow_api_key=True)

    @field_validator("extra_env")
    @classmethod
    def _validate_extra_env(cls, values: dict[str, str]) -> dict[str, str]:
        for key, val in values.items():
            validate_sandbox_env_key(key, allow_api_key=False)
            if "\x00" in val or "\n" in val or "\r" in val:
                raise ValueError(f"Invalid control character in extra_env value for '{key}'.")
        return values


class AdapterResult(_StrictModel):
    """Normalized ACP outcome returned by a harness execution."""

    harness: str
    provider: str
    model: str
    mode: Literal["acp"] = "acp"
    exit_code: int
    timed_out: bool = False
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = Field(ge=0.0)
    command: list[str]
    usage: AdapterUsage = Field(default_factory=AdapterUsage)


class HarnessAdapter(Protocol):
    """Common seam isolating eidos-factory from specific coding-agent ACP binaries."""

    name: str

    def build_command(self, request: AdapterRequest) -> list[str]:
        """Return the argv list (never a shell string) to execute inside the sandbox."""

    def build_env(self, request: AdapterRequest, host_env: Mapping[str, str]) -> dict[str, str]:
        """Return a minimal allowlisted environment containing only declared provider and MCP secrets."""

    def run(self, request: AdapterRequest, host_env: Mapping[str, str] | None = None) -> AdapterResult:
        """Execute the ACP harness against request.workspace with timeout and permission enforcement."""
