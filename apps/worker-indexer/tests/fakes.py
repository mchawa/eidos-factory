"""Test-only in-memory WorkerIndexerRepository fake mirroring PostgreSQL job queue & fencing semantics."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from factory_core.db.types import (
    POLLER_LEADER_LOCK_KEY,
    AuditEventRecord,
    DiscoverySourceRecord,
    ForgeCredentialRecord,
    ForgeKind,
    IndexJobRecord,
    JobStateConflictError,
    QueueStats,
    RepoRecord,
    ServerSettingsRecord,
    SnapshotCreate,
    SnapshotRecord,
    TriggerSource,
    ensure_utc,
    normalize_repo_slug,
    truncate_error_message,
    validate_forge,
    validate_repo_bounds,
    validate_server_settings_bounds,
    validate_trigger_source,
)
from worker_indexer.repositories.protocol import DiscoveredRepoUpsertResult


def _utc_now() -> datetime:
    return datetime.now(UTC)


class InMemoryWorkerIndexerRepository:
    """Test-only in-memory implementation of WorkerIndexerRepository with PG constraint parity."""

    def __init__(self, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self._clock = clock
        self._healthy: bool = True
        self._settings: ServerSettingsRecord | None = None

        self._repo_seq: int = 0
        self._repos: dict[int, RepoRecord] = {}
        self._repos_by_key: dict[tuple[str, str], int] = {}

        self._snapshot_seq: int = 0
        self._snapshots: dict[int, SnapshotRecord] = {}

        self._job_seq: int = 0
        self._jobs: dict[int, IndexJobRecord] = {}

        self._credentials: dict[int, ForgeCredentialRecord] = {}

        self._discovery_seq: int = 0
        self._discovery_sources: dict[int, DiscoverySourceRecord] = {}

        self._audit_seq: int = 0
        self._audits: list[AuditEventRecord] = []

        self._held_leader_locks: set[int] = set()
        self._held_repo_locks: set[int] = set()

    def _now(self) -> datetime:
        return ensure_utc(self._clock()) or _utc_now()

    def set_healthy(self, healthy: bool) -> None:
        self._healthy = healthy

    async def check_health(self) -> bool:
        return self._healthy

    # --- Test Fixtures: Settings & Repos ---

    async def get_server_settings(self) -> ServerSettingsRecord | None:
        return self._settings

    async def update_server_settings(
        self,
        *,
        enable_embeddings: bool | None = None,
        default_history_depth: int | None = None,
        default_max_snapshots: int | None = None,
        default_poll_interval_seconds: int | None = None,
        public_api_url: str | None = None,
        default_rate_limit_rpm: int | None = None,
        presigned_redirect_enabled: bool | None = None,
        presigned_ttl_seconds: int | None = None,
        portal_enabled: bool | None = None,
    ) -> ServerSettingsRecord:
        validate_server_settings_bounds(
            default_history_depth=default_history_depth,
            default_max_snapshots=default_max_snapshots,
            default_poll_interval_seconds=default_poll_interval_seconds,
            default_rate_limit_rpm=default_rate_limit_rpm,
            presigned_ttl_seconds=presigned_ttl_seconds,
        )
        now = self._now()
        base = self._settings or ServerSettingsRecord(
            id=1,
            enable_embeddings=True,
            default_history_depth=500,
            default_max_snapshots=5,
            default_poll_interval_seconds=300,
            public_api_url=None,
            default_rate_limit_rpm=120,
            presigned_redirect_enabled=False,
            presigned_ttl_seconds=300,
            updated_at=now,
            portal_enabled=False,
        )
        self._settings = ServerSettingsRecord(
            id=1,
            enable_embeddings=base.enable_embeddings if enable_embeddings is None else enable_embeddings,
            default_history_depth=(
                base.default_history_depth if default_history_depth is None else default_history_depth
            ),
            default_max_snapshots=(
                base.default_max_snapshots if default_max_snapshots is None else default_max_snapshots
            ),
            default_poll_interval_seconds=(
                base.default_poll_interval_seconds
                if default_poll_interval_seconds is None
                else default_poll_interval_seconds
            ),
            public_api_url=public_api_url if public_api_url is not None else base.public_api_url,
            default_rate_limit_rpm=(
                base.default_rate_limit_rpm if default_rate_limit_rpm is None else default_rate_limit_rpm
            ),
            presigned_redirect_enabled=(
                base.presigned_redirect_enabled if presigned_redirect_enabled is None else presigned_redirect_enabled
            ),
            presigned_ttl_seconds=(
                base.presigned_ttl_seconds if presigned_ttl_seconds is None else presigned_ttl_seconds
            ),
            updated_at=now,
            portal_enabled=base.portal_enabled if portal_enabled is None else portal_enabled,
        )
        return self._settings

    async def create_repo(
        self,
        *,
        forge: ForgeKind,
        slug: str,
        default_branch: str = "main",
        tracked_branches: tuple[str, ...] | list[str] | None = None,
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
    ) -> RepoRecord:
        from factory_core.security import validate_tracked_branches

        valid_forge = validate_forge(forge)
        norm_slug = normalize_repo_slug(slug)
        norm_default = default_branch.strip() or "main"
        norm_tracked = validate_tracked_branches(tracked_branches, default_branch=norm_default)
        validate_repo_bounds(
            history_depth=history_depth,
            max_snapshots=max_snapshots,
            poll_interval_seconds=poll_interval_seconds,
        )
        key = (valid_forge, norm_slug)
        if key in self._repos_by_key:
            raise ValueError(f"Repository '{valid_forge}:{norm_slug}' already exists.")
        self._repo_seq += 1
        now = self._now()
        rec = RepoRecord(
            id=self._repo_seq,
            forge=valid_forge,
            slug=norm_slug,
            default_branch=norm_default,
            tracked_branches=norm_tracked,
            clone_url=clone_url,
            token_env=token_env,
            webhook_secret_env=webhook_secret_env,
            enabled=enabled,
            index_enabled=index_enabled,
            history_depth=history_depth,
            max_snapshots=max_snapshots,
            poll_interval_seconds=poll_interval_seconds,
            last_polled_at=None,
            last_remote_sha=None,
            branch_heads={},
            poll_failure_count=0,
            next_poll_at=None,
            created_at=now,
            updated_at=now,
            portal_enabled=portal_enabled,
            github_app_id=github_app_id,
            github_app_installation_id=github_app_installation_id,
            github_app_private_key_env=github_app_private_key_env,
            github_app_private_key_file=github_app_private_key_file,
        )
        self._repos[rec.id] = rec
        self._repos_by_key[key] = rec.id
        return rec

    async def get_repo(self, repo_id: int) -> RepoRecord | None:
        return self._repos.get(repo_id)

    async def list_repos_due_for_poll(self, *, now: datetime | None = None, limit: int = 100) -> list[RepoRecord]:
        cutoff = ensure_utc(now) or self._now()
        default_interval = self._settings.default_poll_interval_seconds if self._settings is not None else 300
        due = [
            repo
            for repo in self._repos.values()
            if repo.enabled
            and repo.index_enabled
            and (repo.poll_interval_seconds if repo.poll_interval_seconds is not None else default_interval) > 0
            and (repo.next_poll_at is None or repo.next_poll_at <= cutoff)
        ]
        due.sort(key=lambda r: (r.next_poll_at is not None, r.next_poll_at or cutoff, r.id))
        return due[:limit]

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
        existing = self._repos.get(repo_id)
        if existing is None:
            raise KeyError(f"Repository {repo_id} not found.")
        when = ensure_utc(polled_at) or self._now()
        next_at = ensure_utc(next_poll_at) or when
        resolved_last_sha = (
            None
            if clear_last_remote_sha
            else (last_remote_sha if last_remote_sha is not None else existing.last_remote_sha)
        )
        updated = replace(
            existing,
            last_polled_at=when,
            last_remote_sha=resolved_last_sha,
            branch_heads=dict(branch_heads) if branch_heads is not None else dict(existing.branch_heads),
            poll_failure_count=(existing.poll_failure_count + 1) if failed else 0,
            next_poll_at=next_at,
            updated_at=when,
        )
        self._repos[repo_id] = updated
        return updated

    # --- Snapshots ---

    def _upsert_snapshot_locked(self, snapshot: SnapshotCreate, *, update_latest: bool) -> SnapshotRecord:
        if snapshot.repo_id not in self._repos:
            raise KeyError(f"Repository {snapshot.repo_id} not found.")
        if (
            snapshot.uncompressed_bytes < 0
            or snapshot.zstd_bytes < 0
            or snapshot.gzip_bytes < 0
            or snapshot.build_duration_ms < 0
        ):
            raise ValueError("Snapshot byte counts and build_duration_ms must be non-negative.")

        built_at = ensure_utc(snapshot.built_at) or self._now()
        if update_latest:
            for sid, existing in list(self._snapshots.items()):
                if existing.repo_id == snapshot.repo_id and existing.branch == snapshot.branch and existing.is_latest:
                    self._snapshots[sid] = replace(existing, is_latest=False)

        existing_match: SnapshotRecord | None = None
        for existing in self._snapshots.values():
            if (
                existing.repo_id == snapshot.repo_id
                and existing.branch == snapshot.branch
                and existing.commit_sha == snapshot.commit_sha
                and existing.schema_version == snapshot.schema_version
                and existing.embedding_schema_version == snapshot.embedding_schema_version
            ):
                existing_match = existing
                break

        if existing_match is not None:
            rec = SnapshotRecord(
                id=existing_match.id,
                repo_id=snapshot.repo_id,
                commit_sha=snapshot.commit_sha,
                branch=snapshot.branch,
                schema_version=snapshot.schema_version,
                embedding_schema_version=snapshot.embedding_schema_version,
                uncompressed_sha256=snapshot.uncompressed_sha256,
                uncompressed_bytes=snapshot.uncompressed_bytes,
                zstd_object_key=snapshot.zstd_object_key,
                zstd_sha256=snapshot.zstd_sha256,
                zstd_bytes=snapshot.zstd_bytes,
                gzip_object_key=snapshot.gzip_object_key,
                gzip_sha256=snapshot.gzip_sha256,
                gzip_bytes=snapshot.gzip_bytes,
                has_embeddings=snapshot.has_embeddings,
                embedding_warning=snapshot.embedding_warning,
                is_latest=True if update_latest else existing_match.is_latest,
                built_at=built_at,
                build_duration_ms=snapshot.build_duration_ms,
                portal_prefix=snapshot.portal_prefix,
                portal_built_at=ensure_utc(snapshot.portal_built_at),
                portal_warning=snapshot.portal_warning,
            )
            self._snapshots[rec.id] = rec
            return rec

        self._snapshot_seq += 1
        rec = SnapshotRecord(
            id=self._snapshot_seq,
            repo_id=snapshot.repo_id,
            commit_sha=snapshot.commit_sha,
            branch=snapshot.branch,
            schema_version=snapshot.schema_version,
            embedding_schema_version=snapshot.embedding_schema_version,
            uncompressed_sha256=snapshot.uncompressed_sha256,
            uncompressed_bytes=snapshot.uncompressed_bytes,
            zstd_object_key=snapshot.zstd_object_key,
            zstd_sha256=snapshot.zstd_sha256,
            zstd_bytes=snapshot.zstd_bytes,
            gzip_object_key=snapshot.gzip_object_key,
            gzip_sha256=snapshot.gzip_sha256,
            gzip_bytes=snapshot.gzip_bytes,
            has_embeddings=snapshot.has_embeddings,
            embedding_warning=snapshot.embedding_warning,
            is_latest=update_latest,
            built_at=built_at,
            build_duration_ms=snapshot.build_duration_ms,
            portal_prefix=snapshot.portal_prefix,
            portal_built_at=ensure_utc(snapshot.portal_built_at),
            portal_warning=snapshot.portal_warning,
        )
        self._snapshots[rec.id] = rec
        return rec

    async def get_latest_snapshot(self, repo_id: int, *, branch: str | None = None) -> SnapshotRecord | None:
        target_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        if target_branch is None:
            repo = self._repos.get(repo_id)
            target_branch = repo.default_branch if repo is not None else "main"
        for snap in self._snapshots.values():
            if snap.repo_id == repo_id and snap.branch == target_branch and snap.is_latest:
                return snap
        return None

    async def get_branch_latest_snapshots_for_repo(self, repo_id: int) -> dict[str, SnapshotRecord]:
        return {
            snap.branch: snap
            for snap in sorted(self._snapshots.values(), key=lambda s: s.branch)
            if snap.repo_id == repo_id and snap.is_latest
        }

    async def commit_snapshot(
        self,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool = True,
    ) -> SnapshotRecord:
        return self._upsert_snapshot_locked(snapshot, update_latest=update_latest)

    async def list_all_snapshot_object_keys(self) -> set[str]:
        keys: set[str] = set()
        for snap in self._snapshots.values():
            keys.add(snap.zstd_object_key)
            keys.add(snap.gzip_object_key)
        return keys

    async def list_all_portal_prefixes(self) -> set[str]:
        return {
            snap.portal_prefix.strip().rstrip("/")
            for snap in self._snapshots.values()
            if snap.portal_prefix and snap.portal_prefix.strip()
        }

    async def prune_old_snapshots(
        self,
        repo_id: int,
        *,
        max_snapshots: int,
        branch: str | None = None,
    ) -> list[str]:
        if max_snapshots < 1:
            raise ValueError("max_snapshots must be >= 1.")
        target_branch = branch.strip() if isinstance(branch, str) and branch.strip() else None
        rows = [s for s in self._snapshots.values() if s.repo_id == repo_id]
        rows.sort(key=lambda s: (s.is_latest, s.built_at, s.id), reverse=True)
        by_branch: dict[str, list[SnapshotRecord]] = {}
        for snap in rows:
            by_branch.setdefault(snap.branch, []).append(snap)

        keep: list[SnapshotRecord] = []
        prune: list[SnapshotRecord] = []
        for br_name, br_rows in by_branch.items():
            if target_branch is None or br_name == target_branch:
                keep.extend(br_rows[:max_snapshots])
                prune.extend(br_rows[max_snapshots:])
            else:
                keep.extend(br_rows)

        if not prune:
            return []
        keep_keys = {k for s in keep for k in (s.zstd_object_key, s.gzip_object_key)}
        keep_portals = {
            s.portal_prefix.strip().rstrip("/") for s in keep if s.portal_prefix and s.portal_prefix.strip()
        }
        pruned_ids = {s.id for s in prune}
        pruned_keys: set[str] = set()
        for snap in prune:
            del self._snapshots[snap.id]
            for key in (snap.zstd_object_key, snap.gzip_object_key):
                if key not in keep_keys:
                    pruned_keys.add(key)
            if snap.portal_prefix and snap.portal_prefix.strip():
                norm_prefix = snap.portal_prefix.strip().rstrip("/")
                if norm_prefix and norm_prefix not in keep_portals:
                    pruned_keys.add(f"{norm_prefix}/")
        for jid, job in list(self._jobs.items()):
            if job.snapshot_id in pruned_ids:
                self._jobs[jid] = replace(job, snapshot_id=None)
        if self._has_running_job_for_repo(repo_id):
            return []
        return sorted(pruned_keys)

    async def prune_branch_snapshots(
        self,
        repo_id: int,
        *,
        branches: Sequence[str],
    ) -> list[str]:
        target_branches = sorted({b.strip() for b in branches if isinstance(b, str) and b.strip()})
        if not target_branches:
            return []
        active_branches = {
            job.branch for job in self._jobs.values() if job.repo_id == repo_id and job.status in ("queued", "running")
        }
        prunable_set = {b for b in target_branches if b not in active_branches}
        if not prunable_set:
            return []
        rows = [s for s in self._snapshots.values() if s.repo_id == repo_id]
        prune = [s for s in rows if s.branch in prunable_set]
        if not prune:
            return []
        keep = [s for s in rows if s.branch not in prunable_set]
        keep_keys = {k for s in keep for k in (s.zstd_object_key, s.gzip_object_key)}
        keep_portals = {
            s.portal_prefix.strip().rstrip("/") for s in keep if s.portal_prefix and s.portal_prefix.strip()
        }
        pruned_ids = {s.id for s in prune}
        pruned_keys: set[str] = set()
        for snap in prune:
            del self._snapshots[snap.id]
            for key in (snap.zstd_object_key, snap.gzip_object_key):
                if key not in keep_keys:
                    pruned_keys.add(key)
            if snap.portal_prefix and snap.portal_prefix.strip():
                norm_prefix = snap.portal_prefix.strip().rstrip("/")
                if norm_prefix and norm_prefix not in keep_portals:
                    pruned_keys.add(f"{norm_prefix}/")
        for jid, job in list(self._jobs.items()):
            if job.snapshot_id in pruned_ids:
                self._jobs[jid] = replace(job, snapshot_id=None)
        if self._has_running_job_for_repo(repo_id):
            return []
        return sorted(pruned_keys)

    # --- Index Jobs ---

    def _find_queued_job_for_repo(self, repo_id: int, branch: str) -> IndexJobRecord | None:
        for job in self._jobs.values():
            if job.repo_id == repo_id and job.branch == branch and job.status == "queued":
                return job
        return None

    def _has_running_job_for_repo(self, repo_id: int) -> bool:
        return any(job.repo_id == repo_id and job.status == "running" for job in self._jobs.values())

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
        repo = self._repos.get(repo_id)
        if repo is None:
            raise KeyError(f"Repository {repo_id} not found.")
        valid_source = validate_trigger_source(trigger_source)
        if not (1 <= max_attempts <= 20):
            raise ValueError("max_attempts must be between 1 and 20.")
        now = self._now()
        target_branch = (branch or repo.default_branch).strip() or repo.default_branch
        target_run_after = ensure_utc(run_after) or now

        existing = self._find_queued_job_for_repo(repo_id, target_branch)
        if existing is not None:
            updated = replace(
                existing,
                requested_sha=requested_sha,
                trigger_source=valid_source,
                priority=min(existing.priority, priority),
                attempts=0,
                max_attempts=max_attempts,
                run_after=min(existing.run_after, target_run_after),
                error_message=None,
                updated_at=now,
            )
            self._jobs[existing.id] = updated
            return updated

        self._job_seq += 1
        job = IndexJobRecord(
            id=self._job_seq,
            repo_id=repo_id,
            requested_sha=requested_sha,
            branch=target_branch,
            trigger_source=valid_source,
            status="queued",
            priority=priority,
            attempts=0,
            max_attempts=max_attempts,
            run_after=target_run_after,
            worker_id=None,
            lease_expires_at=None,
            started_at=None,
            finished_at=None,
            snapshot_id=None,
            error_message=None,
            created_at=now,
            updated_at=now,
        )
        self._jobs[job.id] = job
        return job

    async def claim_next_job(self, worker_id: str, *, lease_seconds: int = 300) -> IndexJobRecord | None:
        clean_worker = worker_id.strip()
        if not clean_worker:
            raise ValueError("worker_id must not be empty.")
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be >= 1.")
        now = self._now()
        candidates = [
            job
            for job in self._jobs.values()
            if job.status == "queued"
            and job.run_after <= now
            and job.repo_id not in self._held_repo_locks
            and not self._has_running_job_for_repo(job.repo_id)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda j: (j.priority, j.id))
        chosen = candidates[0]
        claimed = replace(
            chosen,
            status="running",
            attempts=chosen.attempts + 1,
            worker_id=clean_worker,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            started_at=now,
            updated_at=now,
        )
        self._jobs[claimed.id] = claimed
        return claimed

    async def heartbeat_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        *,
        lease_seconds: int = 300,
    ) -> bool:
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be >= 1.")
        job = self._jobs.get(job_id)
        if job is None or job.status != "running" or job.worker_id != worker_id or job.attempts != attempts:
            return False
        now = self._now()
        self._jobs[job_id] = replace(
            job,
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            updated_at=now,
        )
        return True

    async def commit_snapshot_and_complete_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        snapshot: SnapshotCreate,
        *,
        update_latest: bool = True,
    ) -> SnapshotRecord | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        if snapshot.repo_id != job.repo_id:
            raise ValueError(f"Snapshot repo_id {snapshot.repo_id} does not match job repo_id {job.repo_id}.")
        if job.status != "running" or job.worker_id != worker_id or job.attempts != attempts:
            return None
        if snapshot.branch != job.branch:
            raise ValueError(f"Snapshot branch {snapshot.branch!r} does not match job branch {job.branch!r}.")
        snap = self._upsert_snapshot_locked(snapshot, update_latest=update_latest)
        now = self._now()
        self._jobs[job_id] = replace(
            job,
            status="succeeded",
            snapshot_id=snap.id,
            finished_at=now,
            lease_expires_at=None,
            error_message=None,
            updated_at=now,
        )
        return snap

    async def fail_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        error_message: str,
        *,
        retry_delay_seconds: int = 30,
    ) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.status != "running" or job.worker_id != worker_id or job.attempts != attempts:
            return False
        now = self._now()
        err = truncate_error_message(error_message)
        if job.attempts >= job.max_attempts:
            self._jobs[job_id] = replace(
                job,
                status="failed",
                error_message=err,
                finished_at=now,
                lease_expires_at=None,
                updated_at=now,
            )
            return True
        if self._find_queued_job_for_repo(job.repo_id, job.branch) is not None:
            self._jobs[job_id] = replace(
                job,
                status="cancelled",
                error_message=truncate_error_message(f"Superseded by newer queued job: {err}"),
                finished_at=now,
                lease_expires_at=None,
                updated_at=now,
            )
            return True
        delay = max(0, retry_delay_seconds)
        self._jobs[job_id] = replace(
            job,
            status="queued",
            error_message=err,
            worker_id=None,
            lease_expires_at=None,
            run_after=now + timedelta(seconds=delay),
            updated_at=now,
        )
        return True

    async def cancel_running_job(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        reason: str,
    ) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.status != "running" or job.worker_id != worker_id or job.attempts != attempts:
            return False
        now = self._now()
        self._jobs[job_id] = replace(
            job,
            status="cancelled",
            error_message=truncate_error_message(reason),
            finished_at=now,
            lease_expires_at=None,
            updated_at=now,
        )
        return True

    async def release_job_lease(
        self,
        job_id: int,
        worker_id: str,
        attempts: int,
        *,
        reason: str = "Worker shutting down; lease released",
    ) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.status != "running" or job.worker_id != worker_id or job.attempts != attempts:
            return False
        now = self._now()
        err = truncate_error_message(reason)
        if self._find_queued_job_for_repo(job.repo_id, job.branch) is not None:
            self._jobs[job_id] = replace(
                job,
                status="cancelled",
                error_message=truncate_error_message(f"Superseded by newer queued job: {err}"),
                finished_at=now,
                lease_expires_at=None,
                updated_at=now,
            )
            return True
        self._jobs[job_id] = replace(
            job,
            status="queued",
            attempts=max(0, job.attempts - 1),
            error_message=err,
            worker_id=None,
            lease_expires_at=None,
            run_after=now,
            updated_at=now,
        )
        return True

    async def reclaim_expired_jobs(
        self,
        *,
        base_backoff_seconds: int = 30,
        max_backoff_seconds: int = 3600,
    ) -> int:
        now = self._now()
        expired = sorted(
            (
                job
                for job in self._jobs.values()
                if job.status == "running" and job.lease_expires_at is not None and job.lease_expires_at <= now
            ),
            key=lambda j: j.id,
        )
        reclaimed = 0
        for job in expired:
            if job.attempts >= job.max_attempts:
                self._jobs[job.id] = replace(
                    job,
                    status="failed",
                    error_message=f"Worker lease expired after {job.attempts}/{job.max_attempts} attempts",
                    finished_at=now,
                    lease_expires_at=None,
                    updated_at=now,
                )
            elif self._find_queued_job_for_repo(job.repo_id, job.branch) is not None:
                self._jobs[job.id] = replace(
                    job,
                    status="cancelled",
                    error_message="Worker lease expired; superseded by newer queued job",
                    finished_at=now,
                    lease_expires_at=None,
                    updated_at=now,
                )
            else:
                delay = min(max_backoff_seconds, max(0, base_backoff_seconds) * (2 ** max(0, job.attempts - 1)))
                self._jobs[job.id] = replace(
                    job,
                    status="queued",
                    worker_id=None,
                    lease_expires_at=None,
                    run_after=now + timedelta(seconds=delay),
                    error_message=f"Worker lease expired (attempt {job.attempts}); requeued with {delay}s backoff",
                    updated_at=now,
                )
            reclaimed += 1
        return reclaimed

    async def get_job(self, job_id: int) -> IndexJobRecord | None:
        return self._jobs.get(job_id)

    async def list_jobs(self, *, repo_id: int | None = None) -> list[IndexJobRecord]:
        rows = [j for j in self._jobs.values() if repo_id is None or j.repo_id == repo_id]
        rows.sort(key=lambda j: (j.created_at, j.id), reverse=True)
        return rows

    async def cancel_job(self, job_id: int, *, reason: str = "Cancelled by admin") -> IndexJobRecord:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Index job {job_id} not found.")
        if job.status not in ("queued", "running"):
            raise JobStateConflictError(f"Job {job_id} in state '{job.status}' cannot be cancelled.")
        now = self._now()
        updated = replace(
            job,
            status="cancelled",
            finished_at=now,
            lease_expires_at=None,
            error_message=truncate_error_message(reason),
            updated_at=now,
        )
        self._jobs[job_id] = updated
        return updated

    async def get_queue_stats(self) -> QueueStats:
        counts = {"queued": 0, "running": 0, "succeeded": 0, "failed": 0, "cancelled": 0}
        for job in self._jobs.values():
            counts[job.status] += 1
        return QueueStats(
            repos_total=len(self._repos),
            repos_enabled=sum(1 for r in self._repos.values() if r.enabled),
            snapshots_total=len(self._snapshots),
            active_tokens=0,
            jobs_queued=counts["queued"],
            jobs_running=counts["running"],
            jobs_succeeded=counts["succeeded"],
            jobs_failed=counts["failed"],
            jobs_cancelled=counts["cancelled"],
        )

    def add_forge_credential(self, credential: ForgeCredentialRecord) -> ForgeCredentialRecord:
        self._credentials[credential.id] = credential
        return credential

    async def get_forge_credential(self, credential_id: int) -> ForgeCredentialRecord | None:
        return self._credentials.get(credential_id)

    async def get_forge_credentials_by_ids(self, credential_ids: Sequence[int]) -> dict[int, ForgeCredentialRecord]:
        return {int(cid): self._credentials[int(cid)] for cid in credential_ids if int(cid) in self._credentials}

    async def get_queue_health_metrics(
        self,
        *,
        now: datetime | None = None,
        overdue_grace_seconds: int = 300,
        poller_enabled: bool = True,
    ) -> Any:
        from worker_indexer.repositories.protocol import QueueHealthMetrics

        cutoff = ensure_utc(now) or self._now()
        overdue_cutoff = cutoff - timedelta(seconds=max(0, int(overdue_grace_seconds)))
        queued_jobs = [job for job in self._jobs.values() if job.status == "queued"]
        runnable_times: list[datetime] = []
        for job in queued_jobs:
            run_after_utc = ensure_utc(job.run_after)
            if run_after_utc is not None and run_after_utc <= cutoff:
                runnable_times.append(run_after_utc)
        oldest_age = 0.0
        if runnable_times:
            oldest_age = max(0.0, (cutoff - min(runnable_times)).total_seconds())

        default_interval = self._settings.default_poll_interval_seconds if self._settings is not None else 300
        stale_count = 0
        for repo in self._repos.values():
            if not repo.enabled or not repo.index_enabled:
                continue
            effective_interval = (
                repo.poll_interval_seconds if repo.poll_interval_seconds is not None else default_interval
            )
            polling_enabled_for_repo = effective_interval > 0
            poll_failed = polling_enabled_for_repo and repo.poll_failure_count > 0
            next_poll_utc = ensure_utc(repo.next_poll_at)
            poll_overdue = (
                poller_enabled
                and polling_enabled_for_repo
                and next_poll_utc is not None
                and next_poll_utc < overdue_cutoff
            )
            has_latest = any(s.repo_id == repo.id and s.is_latest for s in self._snapshots.values())
            has_active_job = any(
                j.repo_id == repo.id and j.status in ("queued", "running") for j in self._jobs.values()
            )
            no_matched_branches = not repo.branch_heads and repo.last_remote_sha is None
            suppress_missing_snapshot = no_matched_branches and (
                repo.poll_failure_count == 0 or not polling_enabled_for_repo
            )
            missing_snapshot = (
                repo.last_polled_at is not None
                and not has_latest
                and not has_active_job
                and not suppress_missing_snapshot
            )
            if poll_failed or poll_overdue or missing_snapshot:
                stale_count += 1

        return QueueHealthMetrics(
            jobs_queued=len(queued_jobs),
            oldest_queued_job_age_seconds=oldest_age,
            repos_stale=stale_count,
        )

    def add_discovery_source(self, source: DiscoverySourceRecord) -> DiscoverySourceRecord:
        self._discovery_sources[source.id] = source
        self._discovery_seq = max(self._discovery_seq, source.id)
        return source

    async def list_discovery_sources_due_for_sync(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[DiscoverySourceRecord]:
        cutoff = ensure_utc(now) or self._now()
        due: list[DiscoverySourceRecord] = []
        for src in self._discovery_sources.values():
            scheduled = (
                src.enabled
                and src.sync_interval_seconds > 0
                and (src.next_sync_at is None or src.next_sync_at <= cutoff)
            )
            if src.sync_requested_at is not None or scheduled:
                due.append(src)
        due.sort(key=lambda s: (s.sync_requested_at is None, s.next_sync_at or cutoff, s.id))
        return due[:limit]

    async def list_repos_for_discovery_source(self, source_id: int) -> list[RepoRecord]:
        return sorted(
            (r for r in self._repos.values() if r.discovery_source_id == source_id),
            key=lambda r: r.id,
        )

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
        valid_forge = validate_forge(forge)
        norm_slug = normalize_repo_slug(slug)
        clean_branch = default_branch.strip() or "main"
        insert_token_env = None if credential_profile_id is not None else token_env
        key = (valid_forge, norm_slug)
        now = self._now()
        existing_id = self._repos_by_key.get(key)
        if existing_id is None:
            self._repo_seq += 1
            rec = RepoRecord(
                id=self._repo_seq,
                forge=valid_forge,
                slug=norm_slug,
                default_branch=clean_branch,
                tracked_branches=(clean_branch,),
                clone_url=clone_url,
                token_env=insert_token_env,
                credential_profile_id=credential_profile_id,
                webhook_secret_env=webhook_secret_env,
                enabled=True,
                index_enabled=default_index_enabled,
                history_depth=None,
                max_snapshots=None,
                poll_interval_seconds=None,
                discovery_source_id=source_id,
                created_at=now,
                updated_at=now,
            )
            self._repos[rec.id] = rec
            self._repos_by_key[key] = rec.id
            return DiscoveredRepoUpsertResult(repo=rec, outcome="registered")

        existing = self._repos[existing_id]
        if existing.discovery_source_id != source_id:
            return DiscoveredRepoUpsertResult(repo=existing, outcome="skipped_manual")

        was_disabled = not existing.enabled
        has_manual_override = existing.github_app_id is not None or existing.credential_profile_id is not None
        if has_manual_override:
            effective_profile_id = existing.credential_profile_id
            effective_token_env = existing.token_env
        elif credential_profile_id is not None:
            effective_profile_id = credential_profile_id
            effective_token_env = None
        else:
            effective_profile_id = None
            effective_token_env = token_env
        default_branch_changed = existing.default_branch != clean_branch
        new_tracked_branches = (
            (clean_branch,)
            if default_branch_changed and existing.tracked_branches == (existing.default_branch,)
            else existing.tracked_branches
        )
        metadata_changed = (
            default_branch_changed
            or existing.clone_url != clone_url
            or existing.token_env != effective_token_env
            or existing.credential_profile_id != effective_profile_id
            or existing.webhook_secret_env != webhook_secret_env
        )
        if not was_disabled and not metadata_changed:
            return DiscoveredRepoUpsertResult(repo=existing, outcome="unchanged")
        updated = replace(
            existing,
            default_branch=clean_branch,
            tracked_branches=new_tracked_branches,
            clone_url=clone_url,
            token_env=effective_token_env,
            credential_profile_id=effective_profile_id,
            webhook_secret_env=webhook_secret_env,
            enabled=True,
            updated_at=now,
        )
        self._repos[existing_id] = updated
        return DiscoveredRepoUpsertResult(
            repo=updated,
            outcome="enabled" if was_disabled else "updated",
            default_branch_changed=default_branch_changed,
        )

    async def disable_discovered_repo(self, repo_id: int, *, source_id: int) -> RepoRecord | None:
        existing = self._repos.get(repo_id)
        if existing is None or existing.discovery_source_id != source_id or not existing.enabled:
            return None
        updated = replace(existing, enabled=False, updated_at=self._now())
        self._repos[repo_id] = updated
        return updated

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
        existing = self._discovery_sources.get(source_id)
        if existing is None:
            return
        clear_before = ensure_utc(clear_sync_request_before)
        new_sync_req = existing.sync_requested_at
        if clear_before is not None and new_sync_req is not None and new_sync_req <= clear_before:
            new_sync_req = None
        updated = replace(
            existing,
            last_synced_at=ensure_utc(synced_at),
            next_sync_at=ensure_utc(next_sync_at),
            last_error=truncate_error_message(error) if error else None,
            last_discovered_count=existing.last_discovered_count if failed else max(0, int(discovered_count)),
            last_registered_count=existing.last_registered_count if failed else max(0, int(registered_count)),
            last_disabled_count=existing.last_disabled_count if failed else max(0, int(disabled_count)),
            sync_failure_count=(existing.sync_failure_count + 1) if failed else 0,
            sync_requested_at=new_sync_req,
            updated_at=ensure_utc(synced_at) or self._now(),
        )
        self._discovery_sources[source_id] = updated

    async def append_audit_event(
        self,
        *,
        actor: str,
        action: str,
        target_type: str,
        target_id: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self._audit_seq += 1
        self._audits.append(
            AuditEventRecord(
                id=self._audit_seq,
                actor=actor.strip() or "worker-indexer:discovery",
                action=action.strip(),
                target_type=target_type.strip(),
                target_id=str(target_id),
                details=dict(details) if details else {},
                created_at=self._now(),
            )
        )

    def leader_lock(self, lock_key: int = POLLER_LEADER_LOCK_KEY) -> AbstractAsyncContextManager[bool]:
        @asynccontextmanager
        async def _ctx() -> AsyncGenerator[bool]:
            if lock_key in self._held_leader_locks:
                yield False
                return
            self._held_leader_locks.add(lock_key)
            try:
                yield True
            finally:
                self._held_leader_locks.discard(lock_key)

        return _ctx()

    def repo_lock(self, repo_id: int) -> AbstractAsyncContextManager[bool]:
        @asynccontextmanager
        async def _ctx() -> AsyncGenerator[bool]:
            if repo_id in self._held_repo_locks:
                yield False
                return
            self._held_repo_locks.add(repo_id)
            try:
                yield True
            finally:
                self._held_repo_locks.discard(repo_id)

        return _ctx()


__all__ = ["InMemoryWorkerIndexerRepository"]
