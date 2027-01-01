"""Service-owned persistence protocol for worker-indexer (PostgreSQL job queue, snapshots, and polling)."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from factory_core.db.types import (
    POLLER_LEADER_LOCK_KEY,
    DiscoverySourceRecord,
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

    async def get_latest_snapshot(self, repo_id: int) -> SnapshotRecord | None:
        """Fetch the current is_latest=True snapshot for repo_id."""
        ...

    async def commit_snapshot(
        self,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool = True,
    ) -> SnapshotRecord:
        """Atomically persist a snapshot and optionally promote it to is_latest=True under a per-repo lock."""
        ...

    async def list_all_snapshot_object_keys(self) -> set[str]:
        """Return all zstd_object_key and gzip_object_key values currently referenced by snapshots."""
        ...

    async def prune_old_snapshots(self, repo_id: int, *, max_snapshots: int) -> list[str]:
        """Prune snapshots beyond max_snapshots (preserving is_latest=True), returning unreferenced S3 keys."""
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
        """Enqueue or coalesce a queued build job for repo_id (at most one queued row per repo)."""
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
        """Record a fenced worker failure, requeuing with backoff, cancelling if superseded, or failing permanently."""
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
        failed: bool = False,
        polled_at: datetime | None = None,
    ) -> RepoRecord:
        """Record a git ls-remote poll outcome, updating poll_failure_count and next_poll_at."""
        ...

    async def get_queue_stats(self) -> QueueStats:
        """Return aggregate repository, snapshot, active token, and job status counts."""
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


__all__ = ["DiscoveredRepoOutcome", "DiscoveredRepoUpsertResult", "WorkerIndexerRepository"]
