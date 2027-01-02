"""Pydantic v2 request and response schemas for the api-index HTTP API (CTR-API-INDEX)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi.exceptions import RequestValidationError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from factory_core.db.types import (
    VALID_TOKEN_ROLES,
    VALID_TOKEN_SCOPE_MODES,
    validate_credential_auth_kind,
    validate_credential_forge,
    validate_credential_name,
    validate_forge,
)
from factory_core.security import (
    INT64_MAX,
    MAX_TRACKED_BRANCHES,
    contains_pem_material,
    validate_branch_name,
    validate_branch_pattern,
    validate_repo_slug,
)

MAX_EMBED_TEXTS = 16
MAX_EMBED_TEXT_CHARS = 16_384

_COMMIT_SHA_RE = re.compile(r"\A[0-9a-fA-F]{7,64}\Z")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def _validate_tracked_branches_field(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in value:
        cleaned = raw.strip()
        if not cleaned:
            continue
        validated = validate_branch_pattern(cleaned)
        if validated not in seen:
            seen.add(validated)
            deduped.append(validated)
    if len(deduped) > MAX_TRACKED_BRANCHES:
        raise ValueError(f"'tracked_branches' supports at most {MAX_TRACKED_BRANCHES} patterns per repository.")
    return deduped


def format_validation_error(exc: ValidationError | RequestValidationError) -> str:
    """Render the first Pydantic/FastAPI validation error into a concise client-facing error message."""
    errors = exc.errors()
    if not errors:
        return "Request validation failed."
    first = errors[0]
    msg = str(first.get("msg", "Invalid request payload."))
    if msg.startswith("Value error, "):
        msg = msg[len("Value error, ") :]
    loc = [str(part) for part in first.get("loc", ()) if part not in ("body",)]
    if loc and not any(part in msg for part in loc):
        return f"'{'.'.join(loc)}': {msg}"
    return msg


def _validate_public_api_url_value(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().rstrip("/")
    if not cleaned:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("'public_api_url' must not contain whitespace or control characters.")
    if "?" in cleaned or "#" in cleaned:
        raise ValueError("'public_api_url' must not contain query parameters or fragments.")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("'public_api_url' must be a valid http:// or https:// URL.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("'public_api_url' must not contain embedded credentials.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("'public_api_url' has an invalid port (expected 1..65535).") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("'public_api_url' port must be between 1 and 65535.")
    return cleaned


class _NoNulStringsModel(BaseModel):
    """Base schema rejecting NUL bytes (\\x00) across all string and string-list fields."""

    @model_validator(mode="after")
    def _reject_nul_bytes(self) -> _NoNulStringsModel:
        for field_name in type(self).model_fields:
            val = getattr(self, field_name)
            if isinstance(val, str) and "\x00" in val:
                raise ValueError(f"'{field_name}' must not contain NUL bytes.")
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and "\x00" in item:
                        raise ValueError(f"'{field_name}' must not contain NUL bytes.")
        return self


class EmbedRequest(BaseModel):
    """Client request schema for POST /v1/embed."""

    model_config = ConfigDict(extra="ignore")

    texts: list[StrictStr] = Field(min_length=1, max_length=MAX_EMBED_TEXTS)
    is_query: StrictBool = False

    @field_validator("texts")
    @classmethod
    def _validate_text_lengths(cls, value: list[str]) -> list[str]:
        for idx, item in enumerate(value):
            if len(item) > MAX_EMBED_TEXT_CHARS:
                raise ValueError(f"'texts[{idx}]' exceeds maximum length of {MAX_EMBED_TEXT_CHARS} characters.")
        return value


class EmbedResponse(BaseModel):
    """Response schema for POST /v1/embed."""

    model_config = ConfigDict(extra="ignore")

    model_id: StrictStr = Field(min_length=1)
    embedding_dim: StrictInt = Field(ge=1)
    embeddings_b64: list[StrictStr]

    @field_validator("model_id")
    @classmethod
    def _validate_model_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("model_id must not be blank.")
        return value


class RepoCreateRequest(_NoNulStringsModel):
    """Request schema for POST /v1/admin/repos and bulk import items."""

    model_config = ConfigDict(extra="ignore")

    forge: StrictStr
    slug: StrictStr
    default_branch: StrictStr | None = "main"
    tracked_branches: list[StrictStr] | None = None
    clone_url: StrictStr | None = None
    token_env: StrictStr | None = None
    webhook_secret_env: StrictStr | None = None
    credential_profile_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_installation_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_private_key_env: StrictStr | None = None
    github_app_private_key_file: StrictStr | None = None
    enabled: StrictBool = True
    index_enabled: StrictBool = True
    portal_enabled: StrictBool | None = None
    history_depth: StrictInt | None = Field(default=None, ge=1, le=100_000)
    max_snapshots: StrictInt | None = Field(default=None, ge=1, le=100)
    poll_interval_seconds: StrictInt | None = Field(default=None, ge=0, le=86_400)
    trigger_rebuild: StrictBool = False

    @field_validator("forge")
    @classmethod
    def _validate_forge_field(cls, value: str) -> str:
        return validate_forge(value.strip().lower())

    @field_validator("slug")
    @classmethod
    def _validate_slug_field(cls, value: str) -> str:
        return validate_repo_slug(value)

    @field_validator("default_branch")
    @classmethod
    def _validate_branch_field(cls, value: str | None) -> str:
        if value is None or not value.strip():
            return "main"
        return validate_branch_name(value)

    @field_validator("tracked_branches")
    @classmethod
    def _validate_tracked_branches(cls, value: list[str] | None) -> list[str] | None:
        return _validate_tracked_branches_field(value)

    @field_validator("token_env", "webhook_secret_env", "github_app_private_key_env", "github_app_private_key_file")
    @classmethod
    def _reject_raw_pem(cls, value: str | None) -> str | None:
        if value is not None and contains_pem_material(value):
            raise ValueError("Credential references must not contain raw private key or PEM material.")
        return value


class RepoBulkItem(RepoCreateRequest):
    """Item schema for POST /v1/admin/repos/bulk."""


class RepoBulkRequest(BaseModel):
    """Top-level envelope schema for POST /v1/admin/repos/bulk."""

    model_config = ConfigDict(extra="ignore")

    repos: list[Any] = Field(min_length=1)
    trigger_rebuild: StrictBool = False


class RepoUpdateRequest(_NoNulStringsModel):
    """Partial update request schema for PATCH /v1/admin/repos/{repo_id}."""

    model_config = ConfigDict(extra="ignore")

    forge: StrictStr | None = None
    default_branch: StrictStr | None = None
    tracked_branches: list[StrictStr] | None = None
    clone_url: StrictStr | None = None
    token_env: StrictStr | None = None
    webhook_secret_env: StrictStr | None = None
    credential_profile_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_installation_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_private_key_env: StrictStr | None = None
    github_app_private_key_file: StrictStr | None = None
    enabled: StrictBool | None = None
    index_enabled: StrictBool | None = None
    portal_enabled: StrictBool | None = None
    history_depth: StrictInt | None = Field(default=None, ge=1, le=100_000)
    max_snapshots: StrictInt | None = Field(default=None, ge=1, le=100)
    poll_interval_seconds: StrictInt | None = Field(default=None, ge=0, le=86_400)

    @field_validator("forge")
    @classmethod
    def _validate_forge_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_forge(value.strip().lower())

    @field_validator("default_branch")
    @classmethod
    def _validate_branch_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_branch_name(value)

    @field_validator("tracked_branches")
    @classmethod
    def _validate_tracked_branches(cls, value: list[str] | None) -> list[str] | None:
        return _validate_tracked_branches_field(value)

    @field_validator("token_env", "webhook_secret_env", "github_app_private_key_env", "github_app_private_key_file")
    @classmethod
    def _reject_raw_pem(cls, value: str | None) -> str | None:
        if value is not None and contains_pem_material(value):
            raise ValueError("Credential references must not contain raw private key or PEM material.")
        return value


class RebuildRequest(_NoNulStringsModel):
    """Request schema for POST /v1/admin/repos/{repo_id}/rebuild."""

    model_config = ConfigDict(extra="ignore")

    sha: StrictStr | None = None
    branch: StrictStr | None = None
    priority: StrictInt | None = Field(default=None, ge=0, le=1000)

    @field_validator("sha")
    @classmethod
    def _validate_sha(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if not _COMMIT_SHA_RE.fullmatch(cleaned):
            raise ValueError("'sha' must be a 7..64 character hexadecimal commit SHA.")
        return cleaned

    @field_validator("branch")
    @classmethod
    def _validate_branch(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return validate_branch_name(value)


class CancelJobRequest(_NoNulStringsModel):
    """Request schema for POST /v1/admin/jobs/{job_id}/cancel."""

    model_config = ConfigDict(extra="ignore")

    reason: StrictStr | None = None


class TokenCreateRequest(_NoNulStringsModel):
    """Request schema for POST /v1/admin/tokens enforcing admin/all_repos scoping rules."""

    model_config = ConfigDict(extra="ignore")

    name: StrictStr
    role: StrictStr = "read"
    scope_mode: StrictStr = "all_repos"
    repo_ids: list[StrictInt] | None = Field(default_factory=list)
    rate_limit_rpm: StrictInt | None = Field(default=None, ge=1, le=100_000)
    expires_at: StrictStr | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if _CONTROL_CHARS_RE.search(value) is not None:
            raise ValueError("'name' must not contain NUL or control characters.")
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 120):
            raise ValueError("'name' must be a non-empty string (1..120 characters).")
        return cleaned

    @field_validator("role")
    @classmethod
    def _validate_role(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned not in VALID_TOKEN_ROLES:
            raise ValueError("'role' must be 'read' or 'admin'.")
        return cleaned

    @field_validator("scope_mode")
    @classmethod
    def _validate_scope_mode(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned not in VALID_TOKEN_SCOPE_MODES:
            raise ValueError("'scope_mode' must be 'all_repos' or 'selected_repos'.")
        return cleaned

    @field_validator("repo_ids")
    @classmethod
    def _validate_repo_ids(cls, value: list[int] | None) -> list[int]:
        if value is None:
            return []
        deduped: list[int] = []
        for rid in value:
            if rid < 1:
                raise ValueError("'repo_ids' entries must be positive integers.")
            if rid not in deduped:
                deduped.append(rid)
        return deduped

    @model_validator(mode="after")
    def _validate_role_scope_consistency(self) -> TokenCreateRequest:
        if self.role == "admin" and self.scope_mode == "selected_repos":
            raise ValueError("Admin tokens must use scope_mode='all_repos'.")
        ids = self.repo_ids or []
        if self.scope_mode == "selected_repos" and not ids:
            raise ValueError("At least one repository ID is required when scope_mode='selected_repos'.")
        if self.scope_mode == "all_repos" and ids:
            raise ValueError("'repo_ids' must be empty when scope_mode='all_repos'.")
        return self

    def parse_expires_at(self) -> datetime | None:
        """Parse optional ISO-8601 expires_at timestamp and enforce that it lies in the future."""
        if self.expires_at is None or not self.expires_at.strip():
            return None
        try:
            dt = datetime.fromisoformat(self.expires_at.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("'expires_at' must be a valid ISO-8601 timestamp.") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        utc = dt.astimezone(UTC)
        if utc <= datetime.now(UTC):
            raise ValueError("'expires_at' must be a future timestamp.")
        return utc


class PortalTicketRequest(BaseModel):
    """Optional request schema for POST /v1/repos/{repo_id}/portal/ticket."""

    model_config = ConfigDict(extra="ignore")

    sha: StrictStr | None = None
    branch: StrictStr | None = None

    @field_validator("sha")
    @classmethod
    def _validate_sha(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if _CONTROL_CHARS_RE.search(value) is not None:
            raise ValueError("'sha' must be 'latest' or a 7..64 character hexadecimal commit SHA.")
        cleaned = value.strip(" ").lower()
        if not cleaned:
            return None
        if cleaned == "latest":
            return "latest"
        if not _COMMIT_SHA_RE.fullmatch(cleaned):
            raise ValueError("'sha' must be 'latest' or a 7..64 character hexadecimal commit SHA.")
        return cleaned

    @field_validator("branch")
    @classmethod
    def _validate_branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if _CONTROL_CHARS_RE.search(value) is not None:
            raise ValueError("'branch' must not contain control characters.")
        cleaned = value.strip(" ")
        if not cleaned:
            return None
        return validate_branch_name(cleaned)


class SettingsUpdateRequest(_NoNulStringsModel):
    """Request schema for PUT /v1/admin/settings."""

    model_config = ConfigDict(extra="ignore")

    enable_embeddings: StrictBool | None = None
    default_history_depth: StrictInt | None = Field(default=None, ge=1, le=100_000)
    default_max_snapshots: StrictInt | None = Field(default=None, ge=1, le=100)
    default_poll_interval_seconds: StrictInt | None = Field(default=None, ge=0, le=86_400)
    public_api_url: StrictStr | None = None
    default_rate_limit_rpm: StrictInt | None = Field(default=None, ge=1, le=100_000)
    presigned_redirect_enabled: StrictBool | None = None
    presigned_ttl_seconds: StrictInt | None = Field(default=None, ge=30, le=3600)
    portal_enabled: StrictBool | None = None

    @field_validator("public_api_url")
    @classmethod
    def _validate_public_url(cls, value: str | None) -> str | None:
        return _validate_public_api_url_value(value)


class RetainedSnapshotSummary(BaseModel):
    """Compact retained snapshot summary exposed for closest merge-base client resolution."""

    model_config = ConfigDict(extra="ignore")

    commit_sha: StrictStr
    schema_version: StrictStr
    embedding_schema_version: StrictStr
    has_embeddings: StrictBool
    built_at: StrictStr


class HealthResponse(BaseModel):
    """Response schema for GET /healthz."""

    status: str
    service: str
    version: str


class ReadyResponse(BaseModel):
    """Response schema for GET /readyz."""

    status: str
    service: str
    db_ok: bool
    storage_ok: bool
    embed_ok: bool


class DiscoverySourceCreateRequest(_NoNulStringsModel):
    """Request schema for POST /v1/admin/discovery-sources."""

    model_config = ConfigDict(extra="ignore")

    forge: StrictStr
    org_or_group: StrictStr
    api_base_url: StrictStr | None = None
    credential_profile_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    token_env: StrictStr | None = None
    webhook_token_env: StrictStr | None = None
    webhook_secret_env: StrictStr | None = None
    require_eidos_dir: StrictBool = True
    topic_filter: list[StrictStr] | None = Field(default_factory=list)
    include_regex: StrictStr | None = None
    exclude_regex: StrictStr | None = None
    default_index_enabled: StrictBool = True
    auto_provision_webhook: StrictBool = False
    sync_interval_seconds: StrictInt = Field(default=3600, ge=0, le=86_400)
    enabled: StrictBool = True

    @field_validator("api_base_url", "token_env", "webhook_token_env", "webhook_secret_env")
    @classmethod
    def _reject_raw_pem(cls, value: str | None) -> str | None:
        if value is not None and contains_pem_material(value):
            raise ValueError("Credential references must not contain raw private key or PEM material.")
        return value

    @field_validator("forge")
    @classmethod
    def _validate_forge(cls, value: str) -> str:
        from factory_core.db.types import validate_discovery_forge

        return validate_discovery_forge(value.strip().lower())

    @field_validator("org_or_group")
    @classmethod
    def _validate_org_not_blank(cls, value: str) -> str:
        cleaned = value.strip().strip("/")
        if not cleaned:
            raise ValueError("'org_or_group' must not be empty.")
        return cleaned

    @field_validator("topic_filter")
    @classmethod
    def _validate_topics(cls, value: list[str] | None) -> list[str]:
        from factory_core.db.types import validate_topic_filter

        return list(validate_topic_filter(value))

    @field_validator("include_regex")
    @classmethod
    def _validate_include_regex(cls, value: str | None) -> str | None:
        from factory_core.db.types import validate_safe_regex

        return validate_safe_regex(value, label="include_regex")

    @field_validator("exclude_regex")
    @classmethod
    def _validate_exclude_regex(cls, value: str | None) -> str | None:
        from factory_core.db.types import validate_safe_regex

        return validate_safe_regex(value, label="exclude_regex")

    @field_validator("sync_interval_seconds")
    @classmethod
    def _validate_sync_interval(cls, value: int) -> int:
        from factory_core.db.types import validate_discovery_bounds

        validate_discovery_bounds(sync_interval_seconds=value)
        return value

    @model_validator(mode="after")
    def _validate_org_for_forge(self) -> DiscoverySourceCreateRequest:
        from factory_core.db.types import validate_org_or_group

        self.org_or_group = validate_org_or_group(self.forge, self.org_or_group)
        return self


class DiscoverySourceUpdateRequest(_NoNulStringsModel):
    """Partial update request schema for PATCH /v1/admin/discovery-sources/{source_id}."""

    model_config = ConfigDict(extra="ignore")

    forge: StrictStr | None = None
    org_or_group: StrictStr | None = None
    api_base_url: StrictStr | None = None
    credential_profile_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    token_env: StrictStr | None = None
    webhook_token_env: StrictStr | None = None
    webhook_secret_env: StrictStr | None = None
    require_eidos_dir: StrictBool | None = None
    topic_filter: list[StrictStr] | None = None
    include_regex: StrictStr | None = None
    exclude_regex: StrictStr | None = None
    default_index_enabled: StrictBool | None = None
    auto_provision_webhook: StrictBool | None = None
    sync_interval_seconds: StrictInt | None = Field(default=None, ge=0, le=86_400)
    enabled: StrictBool | None = None

    @field_validator("api_base_url", "token_env", "webhook_token_env", "webhook_secret_env")
    @classmethod
    def _reject_raw_pem(cls, value: str | None) -> str | None:
        if value is not None and contains_pem_material(value):
            raise ValueError("Credential references must not contain raw private key or PEM material.")
        return value

    @field_validator("forge")
    @classmethod
    def _validate_forge(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from factory_core.db.types import validate_discovery_forge

        return validate_discovery_forge(value.strip().lower())

    @field_validator("topic_filter")
    @classmethod
    def _validate_topics(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        from factory_core.db.types import validate_topic_filter

        return list(validate_topic_filter(value))

    @field_validator("include_regex")
    @classmethod
    def _validate_include_regex(cls, value: str | None) -> str | None:
        from factory_core.db.types import validate_safe_regex

        return validate_safe_regex(value, label="include_regex")

    @field_validator("exclude_regex")
    @classmethod
    def _validate_exclude_regex(cls, value: str | None) -> str | None:
        from factory_core.db.types import validate_safe_regex

        return validate_safe_regex(value, label="exclude_regex")

    @field_validator("sync_interval_seconds")
    @classmethod
    def _validate_sync_interval(cls, value: int | None) -> int | None:
        from factory_core.db.types import validate_discovery_bounds

        validate_discovery_bounds(sync_interval_seconds=value)
        return value


class ForgeCredentialCreateRequest(_NoNulStringsModel):
    """Request schema for POST /v1/admin/credentials."""

    model_config = ConfigDict(extra="ignore")

    name: StrictStr
    forge: StrictStr
    auth_kind: StrictStr
    api_base_url: StrictStr | None = None
    token_env: StrictStr | None = None
    github_app_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_installation_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_private_key_env: StrictStr | None = None
    github_app_private_key_file: StrictStr | None = None

    @field_validator("name")
    @classmethod
    def _validate_name_field(cls, value: str) -> str:
        return validate_credential_name(value)

    @field_validator("forge")
    @classmethod
    def _validate_forge_field(cls, value: str) -> str:
        return validate_credential_forge(value.strip().lower())

    @field_validator("auth_kind")
    @classmethod
    def _validate_auth_kind_field(cls, value: str) -> str:
        return validate_credential_auth_kind(value.strip().lower())

    @field_validator(
        "api_base_url",
        "token_env",
        "github_app_private_key_env",
        "github_app_private_key_file",
    )
    @classmethod
    def _reject_raw_pem(cls, value: str | None) -> str | None:
        if value is not None and contains_pem_material(value):
            raise ValueError("Credential references must not contain raw private key or PEM material.")
        return value


class ForgeCredentialUpdateRequest(_NoNulStringsModel):
    """Partial update request schema for PATCH /v1/admin/credentials/{credential_id}."""

    model_config = ConfigDict(extra="ignore")

    name: StrictStr | None = None
    forge: StrictStr | None = None
    auth_kind: StrictStr | None = None
    api_base_url: StrictStr | None = None
    token_env: StrictStr | None = None
    github_app_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_installation_id: StrictInt | None = Field(default=None, ge=1, le=INT64_MAX)
    github_app_private_key_env: StrictStr | None = None
    github_app_private_key_file: StrictStr | None = None

    @field_validator("name")
    @classmethod
    def _validate_name_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_credential_name(value)

    @field_validator("forge")
    @classmethod
    def _validate_forge_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_credential_forge(value.strip().lower())

    @field_validator("auth_kind")
    @classmethod
    def _validate_auth_kind_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_credential_auth_kind(value.strip().lower())

    @field_validator(
        "api_base_url",
        "token_env",
        "github_app_private_key_env",
        "github_app_private_key_file",
    )
    @classmethod
    def _reject_raw_pem(cls, value: str | None) -> str | None:
        if value is not None and contains_pem_material(value):
            raise ValueError("Credential references must not contain raw private key or PEM material.")
        return value


__all__ = [
    "MAX_EMBED_TEXTS",
    "MAX_EMBED_TEXT_CHARS",
    "CancelJobRequest",
    "DiscoverySourceCreateRequest",
    "DiscoverySourceUpdateRequest",
    "EmbedRequest",
    "EmbedResponse",
    "ForgeCredentialCreateRequest",
    "ForgeCredentialUpdateRequest",
    "HealthResponse",
    "PortalTicketRequest",
    "ReadyResponse",
    "RebuildRequest",
    "RepoBulkItem",
    "RepoBulkRequest",
    "RepoCreateRequest",
    "RepoUpdateRequest",
    "RetainedSnapshotSummary",
    "SettingsUpdateRequest",
    "TokenCreateRequest",
    "format_validation_error",
]
