"""Protocol and Pydantic models for headless coding-agent harness adapters."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from eidos_factory.config.schema import validate_sandbox_env_key


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AdapterUsage(_StrictModel):
    """Optional token-usage metrics parsed from harness output."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class AdapterRequest(_StrictModel):
    """Normalized invocation contract passed to any harness adapter."""

    prompt: str = Field(min_length=1)
    workspace: Path
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    api_key_env: str = Field(min_length=1)
    max_turns: int = Field(default=40, ge=1, le=500)
    max_tool_repetitions: int = Field(default=6, ge=1, le=100)
    timeout_seconds: int = Field(default=1800, ge=1, le=86400)
    read_only: bool = False
    mode: Literal["cli", "acp"] = "cli"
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
    """Normalized outcome returned by a harness execution."""

    harness: str
    provider: str
    model: str
    mode: Literal["cli", "acp"]
    exit_code: int
    timed_out: bool = False
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = Field(ge=0.0)
    command: list[str]
    usage: AdapterUsage = Field(default_factory=AdapterUsage)


class HarnessAdapter(Protocol):
    """Common seam isolating eidos-factory from specific coding-agent CLIs."""

    name: str

    def build_command(self, request: AdapterRequest) -> list[str]:
        """Return the argv list (never a shell string) to execute inside the sandbox."""

    def build_env(self, request: AdapterRequest, host_env: Mapping[str, str]) -> dict[str, str]:
        """Return a minimal allowlisted environment containing only the role's API key."""

    def run(self, request: AdapterRequest, host_env: Mapping[str, str] | None = None) -> AdapterResult:
        """Execute the harness against request.workspace with timeout enforcement."""
