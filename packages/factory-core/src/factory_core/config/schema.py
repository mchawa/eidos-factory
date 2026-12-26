"""Strict Open Factory Spec v0.1 and x-eidos configuration schema."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_ENV_VAR_NAME_RE = re.compile(r"\A[A-Z][A-Z0-9_]*\Z")
_SIMPLE_IDENTIFIER_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_REPO_SEGMENT_RE = re.compile(r"\A[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*\Z")
_IMAGE_REF_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@-]*\Z")
_RESOURCE_CPU_RE = re.compile(r"\A[0-9]+(?:\.[0-9]+)?\Z")
_RESOURCE_MEM_RE = re.compile(r"\A[0-9]+(?:\.[0-9]+)?[kmgKMG]?\Z")
_LITERAL_SECRET_PATTERNS = (
    re.compile(r"\Ask-[A-Za-z0-9_-]{12,}\Z"),
    re.compile(r"\Agh[pousr]_[A-Za-z0-9]{12,}\Z"),
    re.compile(r"\Aglpat-[A-Za-z0-9_-]{12,}\Z"),
    re.compile(r"\AAIza[A-Za-z0-9_-]{20,}\Z"),
)

# Unified case-insensitive denylist for environment keys that must never be forwarded into sandboxes.
FORBIDDEN_SANDBOX_ENV_KEYS: frozenset[str] = frozenset(
    {
        "DATABASE_URL",
        "FACTORY_API_TOKEN",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_WEBHOOK_SECRET",
        "GITLAB_TOKEN",
        "GL_TOKEN",
        "GITLAB_WEBHOOK_TOKEN",
        "SSH_AUTH_SOCK",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "KUBECONFIG",
        "BASH_ENV",
        "ENV",
        "NODE_OPTIONS",
        "JAVA_TOOL_OPTIONS",
        "PERL5OPT",
        "RUBYOPT",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "PATH",
        "HOME",
        "TMPDIR",
        "USER",
        "LOGNAME",
        "SHELL",
        "OPENCODE_CONFIG",
        "OPENCODE_CONFIG_DIR",
        "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_PERMISSION",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    }
)
FORBIDDEN_SANDBOX_ENV_PREFIXES: tuple[str, ...] = (
    "LD_",
    "DYLD_",
    "DOCKER_",
    "PYTHON",
    "GIT_",
    "SSH_",
    "AWS_",
    "GCP_",
    "GOOGLE_CLOUD_",
    "AZURE_",
    "KUBERNETES_",
    "TEMPORAL_",
    "OPENCODE_",
    "XDG_",
)
FORBIDDEN_SANDBOX_ENV_SUFFIXES: tuple[str, ...] = (
    "_TOKEN",
    "_SECRET",
    "_PASSWORD",
    "_PRIVATE_KEY",
)


def is_forbidden_sandbox_env_key(
    key: str,
    *,
    allow_api_key: bool = False,
    extra_forbidden: frozenset[str] | set[str] = frozenset(),
) -> bool:
    """Return True if key is malformed or references a control-plane/host-injection env var."""
    if not key or "=" in key or "\x00" in key or "\n" in key or "\r" in key:
        return True
    upper = key.upper()
    if upper in FORBIDDEN_SANDBOX_ENV_KEYS or upper in {k.upper() for k in extra_forbidden}:
        return True
    if upper.startswith(FORBIDDEN_SANDBOX_ENV_PREFIXES):
        return True
    if upper.endswith(FORBIDDEN_SANDBOX_ENV_SUFFIXES):
        return True
    return not allow_api_key and (upper.endswith("_API_KEY") or upper.endswith("_KEY"))


def validate_sandbox_env_key(
    key: str,
    *,
    allow_api_key: bool = False,
    extra_forbidden: frozenset[str] | set[str] = frozenset(),
) -> str:
    """Validate an env var name for sandbox forwarding, raising ValueError if unsafe."""
    if not _ENV_VAR_NAME_RE.match(key):
        raise ValueError(f"Environment variable name '{key}' must be uppercase ASCII letters, digits, or '_'.")
    if is_forbidden_sandbox_env_key(key, allow_api_key=allow_api_key, extra_forbidden=extra_forbidden):
        raise ValueError(f"Forbidden control-plane or host-injection environment variable: '{key}'.")
    return key


def _validate_env_var_reference(value: str) -> str:
    """Require secret references to be POSIX env-var names, never literal keys."""
    if any(pattern.match(value) for pattern in _LITERAL_SECRET_PATTERNS):
        raise ValueError("Literal API keys or tokens are forbidden; pass an environment variable name instead.")
    if not _ENV_VAR_NAME_RE.match(value):
        raise ValueError(
            f"Secret reference '{value}' must be an uppercase environment variable name (e.g. OPENAI_API_KEY)."
        )
    return value


DEFAULT_PROTECTED_PATHS: tuple[str, ...] = (
    "eidos/policies/**",
    "eidos/eidos.yaml",
    ".github/workflows/**",
    ".github/actions/**",
    ".github/CODEOWNERS",
    "docs/CODEOWNERS",
    ".gitlab-ci.yml",
    ".gitlab-ci.yaml",
    ".gitattributes",
    "CODEOWNERS",
    "**/Dockerfile",
    "**/Dockerfile.*",
    ".dockerignore",
    "deploy/**",
    ".devcontainer/**",
)

DEFAULT_ALLOWED_EGRESS_HOSTS: tuple[str, ...] = (
    "api.anthropic.com",
    "api.openai.com",
    "generativelanguage.googleapis.com",
)


def parse_allowed_secret_envs(raw: str | None) -> tuple[str, ...] | None:
    """Parse optional FACTORY_ALLOWED_SECRET_ENVS comma-separated env-var allowlist (None when unset/blank)."""
    if raw is None or not raw.strip():
        return None
    names: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate:
            continue
        _validate_env_var_reference(candidate)
        if candidate not in seen:
            seen.add(candidate)
            names.append(candidate)
    if not names:
        return None
    return tuple(names)


def validate_secret_env_name(
    name: str,
    *,
    allowed_envs: frozenset[str] | set[str] | tuple[str, ...] | None = None,
    sandbox_secret: bool = True,
    extra_forbidden: frozenset[str] | set[str] = frozenset(),
) -> str:
    """Validate an env-var secret reference against format, allowlist, and sandbox denylist rules.

    - Repo forge credentials (``sandbox_secret=False``) may reference e.g. ``GITHUB_TOKEN`` /
      ``GITHUB_WEBHOOK_SECRET`` / ``GITLAB_TOKEN`` / ``GITLAB_WEBHOOK_TOKEN``.
    - Sandbox-forwarded secrets (``sandbox_secret=True``: provider ``api_key_env`` and MCP ``auth_token_env``)
      additionally enforce ``validate_sandbox_env_key(..., allow_api_key=True, extra_forbidden=...)``.
    """
    cleaned = _validate_env_var_reference(name)
    if allowed_envs is not None and cleaned not in set(allowed_envs):
        raise ValueError(f"Secret env var '{cleaned}' is not permitted by FACTORY_ALLOWED_SECRET_ENVS.")
    if sandbox_secret:
        return validate_sandbox_env_key(cleaned, allow_api_key=True, extra_forbidden=extra_forbidden)
    if cleaned.upper() in {k.upper() for k in extra_forbidden}:
        raise ValueError(
            f"Secret env var '{cleaned}' conflicts with a reserved control-plane, provider, or MCP secret."
        )
    return cleaned


def parse_concurrency_ceiling(raw: str | None) -> int | None:
    """Parse optional FACTORY_MAX_CONCURRENCY_CEILING positive integer cap (None when unset/blank)."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    try:
        value = int(cleaned)
    except ValueError as exc:
        raise ValueError("FACTORY_MAX_CONCURRENCY_CEILING must be a positive integer.") from exc
    if value < 1 or value > 5000:
        raise ValueError("FACTORY_MAX_CONCURRENCY_CEILING must be between 1 and 5000.")
    return value


def validate_concurrency_limit(
    value: int, *, ceiling: int | None = None, field_name: str = "max_concurrent_runs"
) -> int:
    """Validate a concurrency cap against hard bounds and optional FACTORY_MAX_CONCURRENCY_CEILING."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 5000:
        raise ValueError(f"'{field_name}' must be an integer between 1 and 5000.")
    if ceiling is not None and value > ceiling:
        raise ValueError(f"'{field_name}' ({value}) exceeds FACTORY_MAX_CONCURRENCY_CEILING ({ceiling}).")
    return value


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RepositoryRef(_StrictModel):
    owner: str = Field(min_length=1)
    name: str = Field(min_length=1)
    forge: Literal["github", "gitlab", "bare_git"] = "github"
    token_env: str | None = Field(default=None, alias="tokenEnv")
    webhook_secret_env: str | None = Field(default=None, alias="webhookSecretEnv")
    api_base_url: str | None = Field(default=None, alias="apiBaseUrl", min_length=1)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        stripped = value.strip("/")
        if not stripped or ".." in stripped.split("/") or not _REPO_SEGMENT_RE.match(stripped):
            raise ValueError(f"Repository owner '{value}' must be a valid forge namespace.")
        return stripped

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if "/" in value or ".." in value or not _SIMPLE_IDENTIFIER_RE.match(value):
            raise ValueError(f"Repository name '{value}' must be a valid single repository identifier.")
        return value

    @field_validator("token_env", "webhook_secret_env")
    @classmethod
    def _validate_optional_secret_env(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_env_var_reference(value)

    @field_validator("api_base_url")
    @classmethod
    def _validate_api_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlparse(value)
        is_localhost = parsed.hostname in ("localhost", "127.0.0.1", "::1")
        if (
            parsed.scheme not in ("https", "http")
            or (parsed.scheme == "http" and not is_localhost)
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "apiBaseUrl must be a valid https:// URL (http:// allowed for localhost only) "
                "with a hostname, no credentials, and no query/fragment."
            )
        return value.rstrip("/")


class TemporalConfig(_StrictModel):
    address: str = Field(default="localhost:7233", min_length=1)
    namespace: str = Field(default="default", min_length=1)
    task_queue: str = Field(default="eidos-factory", alias="taskQueue", min_length=1)


class WorkerDefaults(_StrictModel):
    harness: Literal["goose", "opencode", "codex", "gemini"] | None = None
    model: str | None = Field(default=None, min_length=1)
    runner: str = Field(min_length=1)

    @field_validator("runner")
    @classmethod
    def _validate_runner(cls, value: str) -> str:
        if "/" in value or "\\" in value or ".." in value or not _SIMPLE_IDENTIFIER_RE.match(value):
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
    allowed_approvers: list[str] = Field(default_factory=list, alias="allowedApprovers")

    @field_validator("hash_sections")
    @classmethod
    def _validate_hash_sections(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values]
        if any(not item for item in cleaned):
            raise ValueError("hashSections entries must be non-empty strings.")
        if "mutations" not in cleaned:
            raise ValueError("hashSections must include 'mutations' to bind SpecDelta mutations.")
        return cleaned

    @field_validator("allowed_approvers")
    @classmethod
    def _validate_allowed_approvers(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values]
        if any(not item for item in cleaned):
            raise ValueError("allowedApprovers entries must be non-empty usernames.")
        return cleaned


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
        checked = _validate_env_var_reference(value)
        return validate_sandbox_env_key(checked, allow_api_key=True)


class RunnerLimitsConfig(_StrictModel):
    default_timeout_seconds: int = Field(default=1800, alias="defaultTimeoutSeconds", ge=30, le=86400)
    max_turns_per_stage: int = Field(default=40, alias="maxTurnsPerStage", ge=1, le=500)
    prebaked_image: str = Field(default="ghcr.io/mchawa/eidos-factory/worker:0.1", alias="prebakedImage", min_length=1)

    @field_validator("prebaked_image")
    @classmethod
    def _validate_prebaked_image(cls, value: str) -> str:
        if not _IMAGE_REF_RE.match(value):
            raise ValueError(f"prebakedImage '{value}' must be a valid container image reference.")
        return value


class HoldoutSuiteConfig(_StrictModel):
    """Strict out-of-repo holdout suite configuration (never allows unsafe host execution from repo config)."""

    suite_dir: str = Field(alias="suiteDir", min_length=1)
    command: list[str] = Field(min_length=1)
    timeout_seconds: int = Field(default=300, alias="timeoutSeconds", ge=1, le=3600)
    image: str | None = Field(default=None, min_length=1)
    cpus: str = Field(default="2", min_length=1)
    memory: str = Field(default="2g", min_length=1)
    pids_limit: int = Field(default=256, alias="pidsLimit", ge=16, le=65536)

    @field_validator("suite_dir")
    @classmethod
    def _validate_suite_dir(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or "," in cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError("holdout.suiteDir must be a valid path without control characters or commas.")
        return cleaned

    @field_validator("command")
    @classmethod
    def _validate_command(cls, values: list[str]) -> list[str]:
        if not values or any(not item or "\x00" in item for item in values):
            raise ValueError("holdout.command must be a non-empty list of non-empty arguments without NUL bytes.")
        return values

    @field_validator("image")
    @classmethod
    def _validate_image(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _IMAGE_REF_RE.match(value):
            raise ValueError(f"holdout.image '{value}' must be a valid container image reference.")
        return value

    @field_validator("cpus")
    @classmethod
    def _validate_cpus(cls, value: str) -> str:
        if not _RESOURCE_CPU_RE.match(value):
            raise ValueError(f"holdout.cpus '{value}' must be a numeric CPU limit (e.g. '2' or '1.5').")
        return value

    @field_validator("memory")
    @classmethod
    def _validate_memory(cls, value: str) -> str:
        if not _RESOURCE_MEM_RE.match(value):
            raise ValueError(f"holdout.memory '{value}' must be a Docker memory limit (e.g. '2g', '512m').")
        return value


class EidosFactoryExtension(_StrictModel):
    base_ref: str = Field(default="origin/main", alias="baseRef", min_length=1)
    strict_drift: bool = Field(default=True, alias="strictDrift")
    fail_on_warnings: bool = Field(default=True, alias="failOnWarnings")
    spec_approval: SpecApprovalConfig = Field(default_factory=SpecApprovalConfig, alias="specApproval")
    protected_paths: list[str] = Field(default_factory=list, alias="protectedPaths")
    merge_policy: MergePolicyConfig = Field(default_factory=MergePolicyConfig, alias="mergePolicy")
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    runners: RunnerLimitsConfig = Field(default_factory=RunnerLimitsConfig)
    temporal: TemporalConfig = Field(default_factory=TemporalConfig)
    holdout: HoldoutSuiteConfig | None = None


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

    @model_validator(mode="after")
    def _validate_provider_keys_not_control_plane_secrets(self) -> FactoryConfig:
        repo_secret_vars: set[str] = set()
        for repo in self.repositories:
            if repo.token_env:
                repo_secret_vars.add(repo.token_env.upper())
            if repo.webhook_secret_env:
                repo_secret_vars.add(repo.webhook_secret_env.upper())
        for provider_name, pcfg in self.x_eidos.providers.items():
            if pcfg.api_key_env.upper() in repo_secret_vars:
                raise ValueError(
                    f"Provider '{provider_name}' apiKeyEnv '{pcfg.api_key_env}' must not reference a repository secret."
                )
        return self
