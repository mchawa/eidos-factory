"""Repository protocol owning the PostgreSQL queries required exclusively by api-index."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from factory_core.db.types import (
    ApiTokenRecord,
    AuditEventRecord,
    CredentialAuthKind,
    DiscoveryForgeKind,
    DiscoverySourceRecord,
    ForgeCredentialRecord,
    ForgeKind,
    IndexJobRecord,
    JobStatus,
    QueueStats,
    RepoRecord,
    RepoUpsertInput,
    ServerSettingsRecord,
    SnapshotRecord,
    TokenRole,
    TokenScopeMode,
    TriggerSource,
)


class ApiIndexRepository(Protocol):
    """Async persistence contract for api-index HTTP routes, auth, webhooks, and admin management."""

    async def check_health(self) -> bool:
        """Return True if PostgreSQL responds cleanly and core api-index tables exist."""
        ...

    def transaction(self) -> AbstractAsyncContextManager[None]:
        """Execute multiple repository mutations atomically inside a single transaction."""
        ...

    # --- Server Settings ---
    async def get_server_settings(self) -> ServerSettingsRecord | None:
        """Fetch singleton server_settings row (id=1), or None before seeding."""
        ...

    async def update_server_settings(
        self,
        *,
        enable_embeddings: bool | None = None,
        default_history_depth: int | None = None,
        default_max_snapshots: int | None = None,
        default_poll_interval_seconds: int | None = None,
        public_api_url: str | None = None,
        clear_public_api_url: bool = False,
        default_rate_limit_rpm: int | None = None,
        presigned_redirect_enabled: bool | None = None,
        presigned_ttl_seconds: int | None = None,
        portal_enabled: bool | None = None,
    ) -> ServerSettingsRecord:
        """Atomically create or update the singleton server_settings row."""
        ...

    # --- Repositories ---
    async def create_repo(
        self,
        *,
        forge: ForgeKind,
        slug: str,
        default_branch: str = "main",
        tracked_branches: Sequence[str] | None = None,
        clone_url: str | None = None,
        token_env: str | None = None,
        webhook_secret_env: str | None = None,
        enabled: bool = True,
        index_enabled: bool = True,
        portal_enabled: bool | None = None,
        history_depth: int | None = None,
        max_snapshots: int | None = None,
        poll_interval_seconds: int | None = None,
        github_app_id: int | None = None,
        github_app_installation_id: int | None = None,
        github_app_private_key_env: str | None = None,
        github_app_private_key_file: str | None = None,
        credential_profile_id: int | None = None,
    ) -> RepoRecord:
        """Register a new repository, raising ValueError if (forge, slug) already exists."""
        ...

    async def upsert_repo(self, item: RepoUpsertInput) -> tuple[RepoRecord, bool]:
        """Insert or update a repository by (forge, slug), returning (record, created)."""
        ...

    async def bulk_upsert_repos(self, items: Sequence[RepoUpsertInput]) -> list[tuple[RepoRecord, bool]]:
        """Atomically upsert a batch of repositories, returning (record, created) per unique item."""
        ...

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        """Fetch a repository by numeric primary key."""
        ...

    async def get_repo_by_forge_slug(self, forge: ForgeKind, slug: str) -> RepoRecord | None:
        """Fetch a repository by case-insensitive (forge, slug)."""
        ...

    async def list_repos(
        self,
        *,
        enabled_only: bool = False,
        enabled: bool | None = None,
        forge: ForgeKind | None = None,
        repo_ids: Sequence[int] | None = None,
        search: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[RepoRecord]:
        """List repositories with optional scoping, search, forge/enabled filters, and pagination."""
        ...

    async def count_repos(
        self,
        *,
        enabled_only: bool = False,
        enabled: bool | None = None,
        forge: ForgeKind | None = None,
        repo_ids: Sequence[int] | None = None,
        search: str | None = None,
    ) -> int:
        """Count repositories matching list_repos filters."""
        ...

    async def get_repo_slugs_by_ids(self, repo_ids: Sequence[int]) -> dict[int, str]:
        """Batch-fetch {repo_id: slug} for the specified repository IDs."""
        ...

    async def update_repo(
        self,
        repo_id: int,
        *,
        default_branch: str | None = None,
        tracked_branches: Sequence[str] | None = None,
        clear_tracked_branches: bool = False,
        clone_url: str | None = None,
        clear_clone_url: bool = False,
        token_env: str | None = None,
        clear_token_env: bool = False,
        webhook_secret_env: str | None = None,
        clear_webhook_secret_env: bool = False,
        enabled: bool | None = None,
        index_enabled: bool | None = None,
        portal_enabled: bool | None = None,
        clear_portal_enabled: bool = False,
        history_depth: int | None = None,
        clear_history_depth: bool = False,
        max_snapshots: int | None = None,
        clear_max_snapshots: bool = False,
        poll_interval_seconds: int | None = None,
        clear_poll_interval_seconds: bool = False,
        github_app_id: int | None = None,
        clear_github_app_id: bool = False,
        github_app_installation_id: int | None = None,
        clear_github_app_installation_id: bool = False,
        github_app_private_key_env: str | None = None,
        clear_github_app_private_key_env: bool = False,
        github_app_private_key_file: str | None = None,
        clear_github_app_private_key_file: bool = False,
        credential_profile_id: int | None = None,
        clear_credential_profile_id: bool = False,
    ) -> RepoRecord:
        """Update repository attributes by ID, raising KeyError if not found."""
        ...

    async def delete_repo(self, repo_id: int) -> bool:
        """Delete a repository (cascading snapshots, jobs, and token bindings)."""
        ...

    # --- Snapshots (Read-Only) ---
    async def get_snapshot(self, snapshot_id: int) -> SnapshotRecord | None:
        """Fetch a snapshot by primary key."""
        ...

    async def get_latest_snapshot(
        self,
        repo_id: int,
        *,
        branch: str | None = None,
        schema_version: str | None = None,
    ) -> SnapshotRecord | None:
        """Fetch the current is_latest=True snapshot (or newest matching schema_version) for (repo_id, branch)."""
        ...

    async def get_snapshot_by_sha(
        self,
        repo_id: int,
        commit_sha: str,
        *,
        branch: str | None = None,
        schema_version: str | None = None,
        embedding_schema_version: str | None = None,
    ) -> SnapshotRecord | None:
        """Fetch a snapshot for repo_id matching commit_sha (optionally scoped to branch)."""
        ...

    async def list_snapshots(
        self,
        repo_id: int,
        *,
        branch: str | None = None,
        has_portal: bool | None = None,
        limit: int = 50,
    ) -> list[SnapshotRecord]:
        """List published snapshots for repo_id ordered newest-first with optional branch/portal filters."""
        ...

    async def count_indexed_repos(self) -> int:
        """Count distinct repositories that currently have at least one is_latest=True snapshot."""
        ...

    async def get_latest_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, SnapshotRecord]:
        """Batch-fetch default-branch is_latest=True snapshots for repo_ids in a single query."""
        ...

    async def get_branch_latest_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, list[SnapshotRecord]]:
        """Batch-fetch all per-branch is_latest=True snapshots for repo_ids in a single query."""
        ...

    async def list_snapshots_for_repos(
        self,
        repo_ids: Sequence[int],
        *,
        max_per_repo: Mapping[int, int] | None = None,
        default_limit: int = 5,
        exclude_snapshot_ids: Collection[int] | None = None,
        branch: str | None = None,
        schema_version: str | None = None,
    ) -> dict[int, list[SnapshotRecord]]:
        """Batch-fetch retained snapshots per repo ordered newest-first, preserving is_latest rows."""
        ...

    async def count_snapshots_for_repos(self, repo_ids: Sequence[int]) -> dict[int, int]:
        """Batch-count snapshots per repo_id in a single GROUP BY query."""
        ...

    # --- Index Jobs (Enqueue, Inspect, Retry, Cancel, Stats) ---
    async def enqueue_job(
        self,
        repo_id: int,
        *,
        requested_sha: str | None = None,
        branch: str | None = None,
        trigger_source: TriggerSource = "admin",
        priority: int = 100,
        max_attempts: int = 3,
        run_after: datetime | None = None,
    ) -> IndexJobRecord:
        """Enqueue or coalesce a queued build job for repo_id."""
        ...

    async def get_job(self, job_id: int) -> IndexJobRecord | None:
        """Fetch an index job by primary key."""
        ...

    async def list_jobs(
        self,
        *,
        repo_id: int | None = None,
        status: JobStatus | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[IndexJobRecord]:
        """List index jobs ordered newest-first with optional filtering."""
        ...

    async def count_jobs(
        self,
        *,
        repo_id: int | None = None,
        status: JobStatus | None = None,
    ) -> int:
        """Count index jobs matching list_jobs filters."""
        ...

    async def get_active_jobs_for_repos(self, repo_ids: Sequence[int]) -> dict[int, list[IndexJobRecord]]:
        """Batch-fetch active (running/queued) jobs for repo_ids ordered running-first, then priority/id ASC."""
        ...

    async def retry_job(self, job_id: int) -> IndexJobRecord:
        """Retry a failed or cancelled job by coalescing a fresh queued job."""
        ...

    async def cancel_job(self, job_id: int, *, reason: str = "Cancelled by admin") -> IndexJobRecord:
        """Cancel a queued or running job (raising JobStateConflictError if already terminal)."""
        ...

    async def get_queue_stats(self) -> QueueStats:
        """Return aggregate repository, snapshot, active token, and job status counts."""
        ...

    # --- API Tokens ---
    async def create_api_token(
        self,
        *,
        name: str,
        token_prefix: str,
        token_hash: str,
        role: TokenRole,
        scope_mode: TokenScopeMode = "all_repos",
        repo_ids: Sequence[int] = (),
        rate_limit_rpm: int | None = None,
        expires_at: datetime | None = None,
        created_by: str = "admin",
    ) -> ApiTokenRecord:
        """Create a hashed API token and optional selected_repos bindings."""
        ...

    async def get_api_token(self, token_id: int) -> ApiTokenRecord | None:
        """Fetch an API token and its scoped repo_ids by ID."""
        ...

    async def get_api_token_by_hash(self, token_hash: str) -> ApiTokenRecord | None:
        """Fetch an API token and its scoped repo_ids by 64-hex SHA-256 token_hash."""
        ...

    async def list_api_tokens(
        self,
        *,
        include_revoked: bool = True,
        limit: int = 200,
        offset: int = 0,
    ) -> list[ApiTokenRecord]:
        """List API tokens ordered newest-first."""
        ...

    async def count_api_tokens(
        self,
        *,
        include_revoked: bool = True,
    ) -> int:
        """Count API tokens matching list_api_tokens filters."""
        ...

    async def revoke_api_token(
        self,
        token_id: int,
        *,
        revoked_at: datetime | None = None,
    ) -> ApiTokenRecord | None:
        """Idempotently revoke an API token by ID, returning None if not found."""
        ...

    async def touch_token_last_used(
        self,
        token_id: int,
        *,
        used_at: datetime | None = None,
    ) -> None:
        """Update last_used_at for a token."""
        ...

    # --- Audit Events ---
    async def append_audit_event(
        self,
        *,
        actor: str,
        action: str,
        target_type: str,
        target_id: str,
        details: Mapping[str, Any] | None = None,
    ) -> AuditEventRecord:
        """Append an immutable operational audit event."""
        ...

    async def list_audit_events(
        self,
        *,
        actor: str | None = None,
        target_type: str | None = None,
        action: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AuditEventRecord]:
        """List audit events ordered newest-first."""
        ...

    async def count_audit_events(
        self,
        *,
        actor: str | None = None,
        target_type: str | None = None,
        action: str | None = None,
    ) -> int:
        """Count audit events matching list_audit_events filters."""
        ...

    # --- Forge Credential Profiles ---
    async def create_forge_credential(
        self,
        *,
        name: str,
        forge: DiscoveryForgeKind,
        auth_kind: CredentialAuthKind,
        api_base_url: str | None = None,
        token_env: str | None = None,
        github_app_id: int | None = None,
        github_app_installation_id: int | None = None,
        github_app_private_key_env: str | None = None,
        github_app_private_key_file: str | None = None,
    ) -> ForgeCredentialRecord:
        """Create a reusable forge credential profile, raising ValueError on duplicate name or constraint failure."""
        ...

    async def get_forge_credential(self, credential_id: int) -> ForgeCredentialRecord | None:
        """Fetch a forge credential profile by primary key."""
        ...

    async def list_forge_credentials(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        auth_kind: CredentialAuthKind | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[ForgeCredentialRecord]:
        """List forge credential profiles ordered by ID."""
        ...

    async def count_forge_credentials(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        auth_kind: CredentialAuthKind | None = None,
    ) -> int:
        """Count forge credential profiles matching list_forge_credentials filters."""
        ...

    async def get_forge_credential_usage_counts(self, credential_ids: Sequence[int]) -> dict[int, tuple[int, int]]:
        """Return ``{credential_id: (repos_count, discovery_sources_count)}`` for the given IDs."""
        ...

    async def get_forge_credentials_by_ids(self, credential_ids: Sequence[int]) -> dict[int, ForgeCredentialRecord]:
        """Batch-fetch forge credential profiles keyed by ID."""
        ...

    async def update_forge_credential(
        self,
        credential_id: int,
        *,
        name: str | None = None,
        auth_kind: CredentialAuthKind | None = None,
        api_base_url: str | None = None,
        clear_api_base_url: bool = False,
        token_env: str | None = None,
        clear_token_env: bool = False,
        github_app_id: int | None = None,
        clear_github_app_id: bool = False,
        github_app_installation_id: int | None = None,
        clear_github_app_installation_id: bool = False,
        github_app_private_key_env: str | None = None,
        clear_github_app_private_key_env: bool = False,
        github_app_private_key_file: str | None = None,
        clear_github_app_private_key_file: bool = False,
        allowed_envs: Collection[str] | None = None,
        allowed_secret_file_dirs: Sequence[str | Path] | None = None,
        allow_private_host: bool = False,
        allow_loopback: bool = False,
    ) -> ForgeCredentialRecord:
        """Atomically merge, validate, and update a forge credential profile under row lock (KeyError if missing)."""
        ...

    async def delete_forge_credential(self, credential_id: int) -> bool:
        """Delete a forge credential profile by ID, raising CredentialInUseError if referenced."""
        ...

    # --- Discovery Sources ---
    async def create_discovery_source(
        self,
        *,
        forge: DiscoveryForgeKind,
        org_or_group: str,
        api_base_url: str | None = None,
        token_env: str | None = None,
        credential_profile_id: int | None = None,
        webhook_token_env: str | None = None,
        webhook_secret_env: str | None = None,
        require_eidos_dir: bool = True,
        topic_filter: Sequence[str] = (),
        include_regex: str | None = None,
        exclude_regex: str | None = None,
        default_index_enabled: bool = True,
        auto_provision_webhook: bool = False,
        sync_interval_seconds: int = 3600,
        enabled: bool = True,
    ) -> DiscoverySourceRecord:
        """Create a discovery source, raising ValueError if (forge, org_or_group) already exists."""
        ...

    async def get_discovery_source(self, source_id: int) -> DiscoverySourceRecord | None:
        """Fetch a discovery source by primary key."""
        ...

    async def list_discovery_sources(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        enabled_only: bool | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[DiscoverySourceRecord]:
        """List discovery sources ordered by ID."""
        ...

    async def count_discovery_sources(
        self,
        *,
        forge: DiscoveryForgeKind | None = None,
        enabled_only: bool | None = None,
    ) -> int:
        """Count discovery sources matching list_discovery_sources filters."""
        ...

    async def update_discovery_source(
        self,
        source_id: int,
        *,
        api_base_url: str | None = None,
        clear_api_base_url: bool = False,
        token_env: str | None = None,
        clear_token_env: bool = False,
        credential_profile_id: int | None = None,
        clear_credential_profile_id: bool = False,
        webhook_token_env: str | None = None,
        clear_webhook_token_env: bool = False,
        webhook_secret_env: str | None = None,
        clear_webhook_secret_env: bool = False,
        require_eidos_dir: bool | None = None,
        topic_filter: Sequence[str] | None = None,
        include_regex: str | None = None,
        clear_include_regex: bool = False,
        exclude_regex: str | None = None,
        clear_exclude_regex: bool = False,
        default_index_enabled: bool | None = None,
        auto_provision_webhook: bool | None = None,
        sync_interval_seconds: int | None = None,
        enabled: bool | None = None,
    ) -> DiscoverySourceRecord:
        """Partially update a discovery source by ID, raising KeyError if not found."""
        ...

    async def delete_discovery_source(self, source_id: int) -> bool:
        """Delete a discovery source by ID (repos keep history with discovery_source_id=NULL)."""
        ...

    async def request_discovery_source_sync(self, source_id: int) -> DiscoverySourceRecord:
        """Mark sync_requested_at=NOW() and next_sync_at=NOW() so the leader worker runs sync promptly."""
        ...


__all__ = ["ApiIndexRepository"]
