"""Strict Open Factory Spec v0.1 and x-eidos configuration schema."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_ENV_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_LITERAL_SECRET_PATTERNS = (
    re.compile(r"^sk-[A-Za-z0-9_-]{12,}$"),
    re.compile(r"^gh[pousr]_[A-Za-z0-9]{12,}$"),
    re.compile(r"^glpat-[A-Za-z0-9_-]{12,}$"),
    re.compile(r"^AIza[A-Za-z0-9_-]{20,}$"),
)


def _validate_env_var_reference(value: str) -> str:
    """Require secret references to be POSIX env-var names, never literal keys."""
    if any(pattern.match(value) for pattern in _LITERAL_SECRET_PATTERNS):
        raise ValueError("Literal API keys or tokens are forbidden; pass an environment variable name instead.")
    if not _ENV_VAR_NAME_RE.match(value):
        raise ValueError(
            f"Secret reference '{value}' must be an uppercase environment variable name (e.g. OPENAI_API_KEY)."
        )
    return value


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RepositoryRef(_StrictModel):
    owner: str = Field(min_length=1)
    name: str = Field(min_length=1)


class WorkerDefaults(_StrictModel):
    harness: Literal["goose", "opencode", "codex", "gemini"] | None = None
    model: str | None = Field(default=None, min_length=1)
    runner: str = Field(min_length=1)

    @field_validator("runner")
    @classmethod
    def _validate_runner(cls, value: str) -> str:
        if "/" in value or ".." in value:
            raise ValueError(f"Runner name '{value}' must be a simple identifier.")
        return value


class NetworkPolicy(_StrictModel):
    allow_egress_hosts: list[str] = Field(default_factory=list, alias="allowEgressHosts")


class SpecApprovalConfig(_StrictModel):
    label: str = Field(default="spec:approved", min_length=1)
    command: str = Field(default="/approve-spec", min_length=1)
    status_context: str = Field(default="eidos/spec-approved", alias="statusContext", min_length=1)
    hash_sections: list[str] = Field(
        default_factory=lambda: ["mutations", "expect"], alias="hashSections", min_length=1
    )


class MergePolicyConfig(_StrictModel):
    mode: Literal["human", "direct_mode_auto", "wave_auto"] = "human"
    wave_batch_size: int = Field(default=15, alias="waveBatchSize", ge=1, le=100)
    require_independent_review: bool = Field(default=True, alias="requireIndependentReview")


class ProviderConfig(_StrictModel):
    api_key_env: str = Field(alias="apiKeyEnv")
    max_concurrent_runs: int = Field(default=20, alias="maxConcurrentRuns", ge=1, le=5000)
    backoff_max_retries: int = Field(default=5, alias="backoffMaxRetries", ge=0, le=20)

    @field_validator("api_key_env")
    @classmethod
    def _validate_api_key_env(cls, value: str) -> str:
        return _validate_env_var_reference(value)


class RunnerLimitsConfig(_StrictModel):
    default_timeout_seconds: int = Field(default=1800, alias="defaultTimeoutSeconds", ge=30, le=86400)
    max_turns_per_stage: int = Field(default=40, alias="maxTurnsPerStage", ge=1, le=500)
    prebaked_image: str = Field(default="ghcr.io/mchawa/eidos/eidos:1", alias="prebakedImage", min_length=1)


class EidosFactoryExtension(_StrictModel):
    base_ref: str = Field(default="origin/main", alias="baseRef", min_length=1)
    strict_drift: bool = Field(default=True, alias="strictDrift")
    fail_on_warnings: bool = Field(default=True, alias="failOnWarnings")
    spec_approval: SpecApprovalConfig = Field(default_factory=SpecApprovalConfig, alias="specApproval")
    protected_paths: list[str] = Field(default_factory=list, alias="protectedPaths")
    merge_policy: MergePolicyConfig = Field(default_factory=MergePolicyConfig, alias="mergePolicy")
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    runners: RunnerLimitsConfig = Field(default_factory=RunnerLimitsConfig)


class FactoryConfig(_StrictModel):
    """Top-level configuration matching Open Factory Spec v0.1 + x-eidos extension."""

    schema_version: Literal["0.1"] = Field(alias="schemaVersion")
    name: str = Field(min_length=1)
    repositories: list[RepositoryRef] = Field(min_length=1)
    worker_defaults: WorkerDefaults = Field(alias="workerDefaults")
    secrets: list[str] = Field(default_factory=list)
    network_policy: NetworkPolicy = Field(default_factory=NetworkPolicy, alias="networkPolicy")
    x_eidos: EidosFactoryExtension = Field(default_factory=EidosFactoryExtension, alias="x-eidos")

    @field_validator("secrets")
    @classmethod
    def _validate_secrets(cls, values: list[str]) -> list[str]:
        return [_validate_env_var_reference(value) for value in values]
