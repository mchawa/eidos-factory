"""Leader-elected bounded-parallel git ls-remote repository poller with jitter and failure backoff."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from factory_core.db.types import POLLER_LEADER_LOCK_KEY, RepoRecord
from factory_core.security import match_tracked_branches
from worker_indexer.api.health import IndexerMetrics
from worker_indexer.config.settings import DEFAULT_POLL_CONCURRENCY, DEFAULT_POLL_TICK_SECONDS
from worker_indexer.repositories import WorkerIndexerRepository
from worker_indexer.services.mirror_cache import MirrorCache, MirrorCacheError

_logger = logging.getLogger(__name__)

DEFAULT_POLL_BATCH_LIMIT = 1000
DEFAULT_LS_REMOTE_TIMEOUT_SECONDS = 30
DEFAULT_BASE_FAILURE_BACKOFF_SECONDS = 60
DEFAULT_MAX_FAILURE_BACKOFF_SECONDS = 3600
DEFAULT_POLL_JITTER_FRACTION = 0.15


@dataclass(frozen=True, slots=True)
class PollCycleResult:
    """Summary of a single leader-elected repository polling cycle."""

    acquired_lock: bool
    checked: int = 0
    enqueued_repo_ids: tuple[int, ...] = ()
    unchanged_repo_ids: tuple[int, ...] = ()
    failed_repo_ids: tuple[int, ...] = ()
    skipped_disabled_repo_ids: tuple[int, ...] = ()


class RepoPoller:
    """Leader-elected concurrent git ls-remote --heads poller enqueuing per-branch jobs when tracked refs advance."""

    def __init__(
        self,
        *,
        state_store: WorkerIndexerRepository,
        mirror_cache: MirrorCache,
        metrics: IndexerMetrics | None = None,
        poll_concurrency: int = DEFAULT_POLL_CONCURRENCY,
        batch_limit: int = DEFAULT_POLL_BATCH_LIMIT,
        ls_remote_timeout_seconds: int = DEFAULT_LS_REMOTE_TIMEOUT_SECONDS,
        base_failure_backoff_seconds: int = DEFAULT_BASE_FAILURE_BACKOFF_SECONDS,
        max_failure_backoff_seconds: int = DEFAULT_MAX_FAILURE_BACKOFF_SECONDS,
        jitter_fraction: float = DEFAULT_POLL_JITTER_FRACTION,
        leader_lock_key: int = POLLER_LEADER_LOCK_KEY,
        clock: Callable[[], datetime] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        if poll_concurrency < 1:
            raise ValueError("poll_concurrency must be >= 1.")
        if batch_limit < 1:
            raise ValueError("batch_limit must be >= 1.")
        if ls_remote_timeout_seconds < 1:
            raise ValueError("ls_remote_timeout_seconds must be >= 1.")
        if jitter_fraction < 0.0:
            raise ValueError("jitter_fraction must be >= 0.0.")

        self.state_store = state_store
        self.mirror_cache = mirror_cache
        self.metrics = metrics
        self.poll_concurrency = int(poll_concurrency)
        self.batch_limit = int(batch_limit)
        self.ls_remote_timeout_seconds = int(ls_remote_timeout_seconds)
        self.base_failure_backoff_seconds = int(base_failure_backoff_seconds)
        self.max_failure_backoff_seconds = int(max_failure_backoff_seconds)
        self.jitter_fraction = float(jitter_fraction)
        self.leader_lock_key = int(leader_lock_key)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._rng: random.Random = rng or random.SystemRandom()

    def _now(self) -> datetime:
        now = self._clock()
        return now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)

    def _compute_jittered_interval(self, base_seconds: int) -> float:
        jitter = self._rng.uniform(0.0, base_seconds * self.jitter_fraction) if self.jitter_fraction > 0 else 0.0
        return float(base_seconds) + jitter

    def _compute_failure_backoff_seconds(self, base_interval: int, prior_failures: int) -> float:
        exponent = min(max(0, prior_failures) + 1, 10)
        base = max(base_interval, self.base_failure_backoff_seconds)
        raw_delay = min(self.max_failure_backoff_seconds, base * (2**exponent))
        jitter = self._rng.uniform(0.0, raw_delay * self.jitter_fraction) if self.jitter_fraction > 0 else 0.0
        return min(float(self.max_failure_backoff_seconds), float(raw_delay) + jitter)

    async def _poll_single_repo(
        self,
        repo: RepoRecord,
        *,
        default_interval_seconds: int,
        semaphore: asyncio.Semaphore,
    ) -> tuple[str, int]:
        effective_interval = (
            repo.poll_interval_seconds if repo.poll_interval_seconds is not None else default_interval_seconds
        )
        if effective_interval <= 0:
            return "disabled", repo.id

        async with semaphore:
            now = self._now()
            try:
                remote_heads = await asyncio.to_thread(
                    self.mirror_cache.ls_remote_heads,
                    repo,
                    timeout=self.ls_remote_timeout_seconds,
                )
            except (MirrorCacheError, OSError) as exc:
                _logger.warning("git ls-remote --heads failed for repo %s (%s): %s", repo.id, repo.slug, exc)
                backoff_sec = self._compute_failure_backoff_seconds(effective_interval, repo.poll_failure_count)
                await self.state_store.record_repo_poll_result(
                    repo.id,
                    next_poll_at=now + timedelta(seconds=backoff_sec),
                    failed=True,
                    polled_at=now,
                )
                if self.metrics is not None:
                    self.metrics.poller_checks.inc(outcome="failed")
                return "failed", repo.id

            matched_heads = {
                branch: sha.lower()
                for branch, sha in remote_heads.items()
                if match_tracked_branches(branch, repo.tracked_branches)
            }
            if not matched_heads:
                _logger.warning(
                    "No remote branches matching %s found via git ls-remote --heads for repo %s (%s)",
                    list(repo.tracked_branches),
                    repo.id,
                    repo.slug,
                )
                backoff_sec = self._compute_failure_backoff_seconds(effective_interval, repo.poll_failure_count)
                await self.state_store.record_repo_poll_result(
                    repo.id,
                    next_poll_at=now + timedelta(seconds=backoff_sec),
                    failed=True,
                    polled_at=now,
                )
                if self.metrics is not None:
                    self.metrics.poller_checks.inc(outcome="failed")
                return "failed", repo.id

            enqueued_any = False
            for branch, remote_sha in sorted(matched_heads.items()):
                prev_sha = repo.branch_heads.get(branch)
                # Backward-compatible upgrade fallback: seed default_branch from legacy last_remote_sha.
                if prev_sha is None and branch == repo.default_branch and repo.last_remote_sha is not None:
                    prev_sha = repo.last_remote_sha
                if prev_sha is not None:
                    branch_changed = prev_sha.lower() != remote_sha.lower()
                else:
                    latest_snap = await self.state_store.get_latest_snapshot(repo.id, branch=branch)
                    branch_changed = latest_snap is None or latest_snap.commit_sha.lower() != remote_sha.lower()

                if branch_changed:
                    await self.state_store.enqueue_job(
                        repo.id,
                        requested_sha=remote_sha,
                        branch=branch,
                        trigger_source="poll",
                    )
                    enqueued_any = True

            next_delay = self._compute_jittered_interval(effective_interval)
            await self.state_store.record_repo_poll_result(
                repo.id,
                next_poll_at=now + timedelta(seconds=next_delay),
                last_remote_sha=matched_heads.get(repo.default_branch),
                branch_heads=matched_heads,
                failed=False,
                polled_at=now,
            )

            outcome = "enqueued" if enqueued_any else "unchanged"
            if self.metrics is not None:
                self.metrics.poller_checks.inc(outcome=outcome)
            return outcome, repo.id

    async def poll_once(self) -> PollCycleResult:
        """Run one leader-elected polling pass across all due repositories."""
        async with self.state_store.leader_lock(self.leader_lock_key) as acquired:
            if not acquired:
                if self.metrics is not None:
                    self.metrics.poller_cycles.inc(leader="false")
                return PollCycleResult(acquired_lock=False)

            if self.metrics is not None:
                self.metrics.poller_cycles.inc(leader="true")

            now = self._now()
            settings = await self.state_store.get_server_settings()
            default_interval = settings.default_poll_interval_seconds if settings is not None else 300
            due_repos = await self.state_store.list_repos_due_for_poll(now=now, limit=self.batch_limit)
            if not due_repos:
                return PollCycleResult(acquired_lock=True)

            semaphore = asyncio.Semaphore(self.poll_concurrency)
            tasks = [
                self._poll_single_repo(repo, default_interval_seconds=default_interval, semaphore=semaphore)
                for repo in due_repos
            ]
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)

            enqueued: list[int] = []
            unchanged: list[int] = []
            failed: list[int] = []
            disabled: list[int] = []

            for repo, item in zip(due_repos, outcomes, strict=True):
                if isinstance(item, BaseException):
                    _logger.error("Unexpected poller error for repo %s: %s", repo.id, item)
                    failed.append(repo.id)
                    if self.metrics is not None:
                        self.metrics.poller_checks.inc(outcome="failed")
                    continue
                status, rid = item
                if status == "enqueued":
                    enqueued.append(rid)
                elif status == "unchanged":
                    unchanged.append(rid)
                elif status == "failed":
                    failed.append(rid)
                else:
                    disabled.append(rid)

            return PollCycleResult(
                acquired_lock=True,
                checked=len(enqueued) + len(unchanged) + len(failed),
                enqueued_repo_ids=tuple(enqueued),
                unchanged_repo_ids=tuple(unchanged),
                failed_repo_ids=tuple(failed),
                skipped_disabled_repo_ids=tuple(disabled),
            )

    async def run_forever(
        self,
        stop_event: asyncio.Event,
        *,
        tick_seconds: float = DEFAULT_POLL_TICK_SECONDS,
    ) -> None:
        """Continuously run leader-elected polling passes until stop_event is set."""
        interval = max(0.05, float(tick_seconds))
        while not stop_event.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.exception("Repository polling cycle encountered an unexpected error.")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=interval)


__all__ = [
    "DEFAULT_BASE_FAILURE_BACKOFF_SECONDS",
    "DEFAULT_LS_REMOTE_TIMEOUT_SECONDS",
    "DEFAULT_MAX_FAILURE_BACKOFF_SECONDS",
    "DEFAULT_POLL_BATCH_LIMIT",
    "DEFAULT_POLL_CONCURRENCY",
    "DEFAULT_POLL_JITTER_FRACTION",
    "DEFAULT_POLL_TICK_SECONDS",
    "PollCycleResult",
    "RepoPoller",
]
