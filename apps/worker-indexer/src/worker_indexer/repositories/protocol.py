"""Service-owned persistence protocol for worker-indexer (PostgreSQL job queue, snapshots, and polling)."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol

from factory_core.db.types import (
    POLLER_LEADER_LOCK_KEY,
    IndexJobRecord,
    QueueStats,
    RepoRecord,
    ServerSettingsRecord,
    SnapshotCreate,
    SnapshotRecord,
    TriggerSource,
)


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

    def leader_lock(self, lock_key: int = POLLER_LEADER_LOCK_KEY) -> AbstractAsyncContextManager[bool]:
        """Non-blocking session-level leader advisory lock context manager for polling and orphan GC."""
        ...

    def repo_lock(self, repo_id: int) -> AbstractAsyncContextManager[bool]:
        """Non-blocking session-level per-repo advisory lock coordinating snapshot pruning with claim_next_job."""
        ...


__all__ = ["WorkerIndexerRepository"]
