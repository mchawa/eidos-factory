"""Service-owned persistence protocol for worker-indexer (PostgreSQL job queue, snapshots, and polling)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from factory_core.db.types import (
    POLLER_LEADER_LOCK_KEY,
    DiscoverySourceRecord,
    ForgeCredentialRecord,
    ForgeKind,
    IndexJobRecord,
    QueueStats,
    RepoRecord,
    ServerSettingsRecord,
    SnapshotCreate,
    SnapshotRecord,
    TriggerSource,
)

DiscoveredRepoOutcome = Literal["registered", "updated", "enabled", "unchanged", "skipped_manual"]


@dataclass(frozen=True, slots=True)
class DiscoveredRepoUpsertResult:
    """Result returned by upsert_discovered_repo."""

    repo: RepoRecord
    outcome: DiscoveredRepoOutcome
    default_branch_changed: bool = False


@dataclass(frozen=True, slots=True)
class QueueHealthMetrics:
    """Aggregate cluster queue depth, runnable lag age, and stale-repository counts for Prometheus gauges."""

    jobs_queued: int
    oldest_queued_job_age_seconds: float
    repos_stale: int


class WorkerIndexerRepository(Protocol):
    """Async persistence contract scoped strictly to worker-indexer operations."""

    async def check_health(self) -> bool:
        """Return True if PostgreSQL responds cleanly."""
        ...

    async def get_server_settings(self) -> ServerSettingsRecord | None:
        """Fetch singleton server_settings row (id=1), or None before seeding."""
        ...

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        """Fetch a registered repository by primary key."""
        ...

    async def get_latest_snapshot(self, repo_id: int, *, branch: str | None = None) -> SnapshotRecord | None:
        """Fetch the current is_latest=True snapshot for (repo_id, branch), defaulting to repo.default_branch."""
        ...

    async def get_branch_latest_snapshots_for_repo(self, repo_id: int) -> dict[str, SnapshotRecord]:
        """Batch-fetch all is_latest=True snapshots for repo_id keyed by branch name."""
        ...

    async def commit_snapshot(
        self,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool = True,
    ) -> SnapshotRecord:
        """Atomically persist a snapshot and optionally promote it to is_latest=True for (repo_id, branch)."""
        ...

    async def list_all_snapshot_object_keys(self) -> set[str]:
        """Return all zstd_object_key and gzip_object_key values currently referenced by snapshots."""
        ...

    async def list_all_portal_prefixes(self) -> set[str]:
        """Return all normalized portal_prefix values currently referenced by snapshots (no trailing '/')."""
        ...

    async def prune_old_snapshots(
        self,
        repo_id: int,
        *,
        max_snapshots: int,
        branch: str | None = None,
    ) -> list[str]:
        """Prune snapshots beyond max_snapshots per (repo_id, branch), protecting cross-branch shared object keys and portal prefixes (ending with '/')."""
        ...

    async def prune_branch_snapshots(
        self,
        repo_id: int,
        *,
        branches: Sequence[str],
    ) -> list[str]:
        """Prune snapshots for deleted or untracked branches of repo_id, returning unreferenced object keys and portal prefixes (ending with '/') safe to delete."""
        ...

    async def enqueue_job(
        self,
        repo_id: int,
        *,
        requested_sha: str | None = None,
        branch: str | None = None,
        trigger_source: TriggerSource = "poll",
        priority: int = 100,
        max_attempts: int = 3,
        run_after: datetime | None = None,
    ) -> IndexJobRecord:
        """Enqueue or coalesce a queued build job for (repo_id, branch)."""
        ...

    async def claim_next_job(self, worker_id: str, *, lease_seconds: int = 300) -> IndexJobRecord | None:
        """Claim the highest-priority ready queued job for a repo without an active running job."""
        ...

    async def heartbeat_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        *,
        lease_seconds: int = 300,
    ) -> bool:
        """Extend the lease for a running job fenced by (id, worker_id, attempts)."""
        ...

    async def commit_snapshot_and_complete_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool = True,
    ) -> SnapshotRecord | None:
        """Atomically verify fence, commit snapshot, and mark job succeeded; returns None if fenced."""
        ...

    async def fail_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        error_message: str,
        *,
        retry_delay_seconds: int = 30,
    ) -> bool:
        """Record a fenced worker failure, requeuing with backoff, cancelling if superseded on same branch, or failing permanently."""
        ...

    async def cancel_running_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        reason: str,
    ) -> bool:
        """Immediately transition a fenced running job to terminal cancelled (e.g. deleted/disabled repository)."""
        ...

    async def release_job_lease(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        *,
        reason: str = "Worker shutting down; lease released",
    ) -> bool:
        """Release a fenced running job lease on graceful shutdown, immediately requeuing without burning an attempt (or cancelling if superseded)."""
        ...

    async def reclaim_expired_jobs(
        self,
        *,
        base_backoff_seconds: int = 30,
        max_backoff_seconds: int = 3600,
    ) -> int:
        """Recover running jobs whose lease has expired without violating unique queued/running constraints."""
        ...

    async def list_repos_due_for_poll(self, *, now: datetime | None = None, limit: int = 100) -> list[RepoRecord]:
        """Return enabled, index-enabled repositories whose next_poll_at is NULL or <= now."""
        ...

    async def record_repo_poll_result(
        self,
        repo_id: int,
        *,
        next_poll_at: datetime,
        last_remote_sha: str | None = None,
        clear_last_remote_sha: bool = False,
        branch_heads: dict[str, str] | None = None,
        failed: bool = False,
        polled_at: datetime | None = None,
    ) -> RepoRecord:
        """Record a git ls-remote poll outcome, updating branch_heads, poll_failure_count, and next_poll_at."""
        ...

    async def get_queue_stats(self) -> QueueStats:
        """Return aggregate repository, snapshot, active token, and job status counts."""
        ...

    # --- Forge Credential Profiles (Read-Only) ---
    async def get_forge_credential(self, credential_id: int) -> ForgeCredentialRecord | None:
        """Fetch a reusable forge_credentials profile by primary key."""
        ...

    async def get_forge_credentials_by_ids(self, credential_ids: Sequence[int]) -> dict[int, ForgeCredentialRecord]:
        """Batch-fetch forge_credentials profiles keyed by ID."""
        ...

    async def get_queue_health_metrics(
        self,
        *,
        now: datetime | None = None,
        overdue_grace_seconds: int = 300,
        poller_enabled: bool = True,
    ) -> QueueHealthMetrics:
        """Return queued job count, oldest runnable job age in seconds, and stale enabled repo count."""
        ...

    # --- Discovery Sources ---
    async def list_discovery_sources_due_for_sync(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[DiscoverySourceRecord]:
        """Return discovery sources due for scheduled sync or flagged with sync_requested_at."""
        ...

    async def list_repos_for_discovery_source(self, source_id: int) -> list[RepoRecord]:
        """Return all repositories owned by discovery_source_id (enabled and disabled)."""
        ...

    async def upsert_discovered_repo(
        self,
        *,
        source_id: int,
        forge: ForgeKind,
        slug: str,
        default_branch: str,
        clone_url: str,
        token_env: str | None,
        webhook_secret_env: str | None,
        default_index_enabled: bool,
        credential_profile_id: int | None = None,
    ) -> DiscoveredRepoUpsertResult:
        """Insert a new discovered repo or update/re-enable a repo owned by source_id (never hijacks manual repos)."""
        ...

    async def disable_discovered_repo(self, repo_id: int, *, source_id: int) -> RepoRecord | None:
        """Soft-disable (enabled=False) a repo strictly owned by source_id, returning None if already disabled/unowned."""
        ...

    async def record_discovery_source_sync_result(
        self,
        source_id: int,
        *,
        synced_at: datetime,
        next_sync_at: datetime | None,
        discovered_count: int,
        registered_count: int,
        disabled_count: int,
        error: str | None = None,
        failed: bool = False,
        clear_sync_request_before: datetime | None = None,
    ) -> None:
        """Persist sync telemetry, failure count, backoff schedule, and race-safe clearing of sync_requested_at."""
        ...

    async def append_audit_event(
        self,
        *,
        actor: str,
        action: str,
        target_type: str,
        target_id: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        """Append an immutable operational audit event for discovery mutations."""
        ...

    def leader_lock(self, lock_key: int = POLLER_LEADER_LOCK_KEY) -> AbstractAsyncContextManager[bool]:
        """Non-blocking session-level leader advisory lock context manager for polling, discovery, and orphan GC."""
        ...

    def repo_lock(self, repo_id: int) -> AbstractAsyncContextManager[bool]:
        """Non-blocking session-level per-repo advisory lock coordinating snapshot pruning with claim_next_job."""
        ...


__all__ = [
    "DiscoveredRepoOutcome",
    "DiscoveredRepoUpsertResult",
    "QueueHealthMetrics",
    "WorkerIndexerRepository",
]
