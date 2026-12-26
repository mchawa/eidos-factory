"""Temporal worker daemon wiring control-plane and per-provider activity queues."""

from __future__ import annotations

import asyncio
import contextlib
import re
import signal
from collections.abc import Coroutine, Mapping, Sequence
from datetime import timedelta
from typing import Any, Protocol

from temporalio import activity
from temporalio.client import Client
from temporalio.worker import Worker

from eidos_factory.config.schema import ProviderConfig, TemporalConfig
from eidos_factory.db.repository import FactoryStateStore, LockRequest
from eidos_factory.metrics.ramp import WaveCircuitBreaker
from eidos_factory.scheduler.locks import LockManager, _normalize_file_path
from eidos_factory.scheduler.spec_allocator import SpecIdAllocator
from eidos_factory.scheduler.waves import WaveMergeDriver
from eidos_factory.workflows.archive import DeltaArchiveResult, DeltaArchiveWorkflow
from eidos_factory.workflows.single_pr import (
    BuildVerifyOutcome,
    DraftSpecPlan,
    LockAttemptResult,
    PublishOutcome,
    ReviewOutcome,
    SinglePRTicketWorkflow,
    provider_task_queue,
)
from eidos_factory.workflows.wave_driver import run_wave_merge_batch, select_disjoint_wave_tickets
from eidos_factory.workflows.wave_merge import WaveCandidateSelection, WaveMergeOutcome, WaveMergeWorkflow

_ENTITY_ID_RE = re.compile(
    r"\A(?:SYS|CNT|CMP|DOM|CAP|PER|POL|CTR|DEC|INV|DS|CLT|UIC|SCR|FLOW|ARCH|DLT|EXP)-[A-Z0-9][A-Z0-9_-]*\Z"
)


async def _run_with_heartbeats[T](coro: Coroutine[Any, Any, T], *, interval_seconds: float = 15.0) -> T:
    """Emit periodic Temporal activity heartbeats while running a long-lived stage coroutine."""
    if not activity.in_activity():
        return await coro

    async def _heartbeat_loop() -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            activity.heartbeat()

    activity.heartbeat()
    hb_task = asyncio.create_task(_heartbeat_loop())
    try:
        return await coro
    finally:
        hb_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await hb_task


class StageExecutor(Protocol):
    """Pluggable executor for sandboxed planner, builder, reviewer, publisher, and archive stages."""

    async def run_exploration_spike(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
    ) -> None: ...

    async def open_draft_spec_pr(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
    ) -> DraftSpecPlan: ...

    async def build_and_verify(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        expected_contract_hash: str,
        provider: str,
        model: str,
        title: str = "",
        body: str = "",
        file_paths: Sequence[str] = (),
        delta_path: str = "",
    ) -> BuildVerifyOutcome: ...

    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
        provider: str | None = None,
    ) -> ReviewOutcome: ...

    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
        title: str = "",
    ) -> PublishOutcome: ...

    async def publish_commit_statuses(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        head_sha: str,
        is_planned: bool,
    ) -> None: ...

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult: ...


def _lock_request_from_scope(raw_scope: str) -> LockRequest:
    cleaned = raw_scope.strip()
    if cleaned.startswith("blast:"):
        target = cleaned[6:].strip()
        if not target:
            raise ValueError("Blast-radius lock scope cannot be empty.")
        return LockRequest(scope_kind="entity_blast_radius", scope_key=target, operation="read_guard")
    if _ENTITY_ID_RE.fullmatch(cleaned):
        return LockRequest(scope_kind="entity_direct", scope_key=cleaned, operation="modify")
    return LockRequest(scope_kind="file_path", scope_key=_normalize_file_path(cleaned), operation="modify")


class FactoryActivities:
    """Temporal activities registered across control-plane and per-provider worker queues."""

    def __init__(
        self,
        *,
        spec_allocator: SpecIdAllocator,
        lock_manager: LockManager,
        stage_executor: StageExecutor,
        heartbeat_interval_seconds: float = 15.0,
        state_store: FactoryStateStore | None = None,
        wave_merge_driver: WaveMergeDriver | None = None,
        wave_circuit_breaker: WaveCircuitBreaker | None = None,
        expected_repo_id: int | None = None,
    ) -> None:
        self._spec_allocator = spec_allocator
        self._lock_manager = lock_manager
        self._stage_executor = stage_executor
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._state_store = state_store
        self._wave_merge_driver = wave_merge_driver
        self._wave_circuit_breaker = wave_circuit_breaker
        self._expected_repo_id = expected_repo_id

    def _assert_wave_repo_id(self, repo_id: int) -> None:
        if self._expected_repo_id is not None and repo_id != self._expected_repo_id:
            raise ValueError(
                f"Worker wave activity bound to repo_id={self._expected_repo_id}, refusing foreign repo_id={repo_id}."
            )

    @activity.defn(name="allocate_spec_id")
    async def allocate_spec_id(self, repo_id: int, prefix: str, year: int | None = None) -> str:
        if prefix not in ("DLT", "EXP"):
            raise ValueError(f"Unsupported spec prefix: '{prefix}'")
        typed_prefix = "DLT" if prefix == "DLT" else "EXP"
        return await self._spec_allocator.allocate(repo_id, typed_prefix, year=year)

    @activity.defn(name="acquire_locks")
    async def acquire_locks(self, repo_id: int, ticket_id: int, lock_scopes: Sequence[str]) -> LockAttemptResult:
        requests = [_lock_request_from_scope(scope) for scope in lock_scopes]
        result = await self._lock_manager.acquire(repo_id, ticket_id, requests)
        return LockAttemptResult(
            acquired=result.acquired,
            conflicting_ticket_ids=result.conflicting_ticket_ids,
        )

    @activity.defn(name="release_locks")
    async def release_locks(self, repo_id: int, ticket_id: int) -> int:
        return await self._lock_manager.release(repo_id, ticket_id)

    @activity.defn(name="run_exploration_spike")
    async def run_exploration_spike(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
    ) -> None:
        await _run_with_heartbeats(
            self._stage_executor.run_exploration_spike(repo_id, ticket_id, spec_id, title, body, provider, model),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    @activity.defn(name="open_draft_spec_pr")
    async def open_draft_spec_pr(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
    ) -> DraftSpecPlan:
        return await _run_with_heartbeats(
            self._stage_executor.open_draft_spec_pr(repo_id, ticket_id, spec_id, title, body, provider, model),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    @activity.defn(name="build_and_verify")
    async def build_and_verify(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        expected_contract_hash: str,
        provider: str,
        model: str,
        title: str = "",
        body: str = "",
        file_paths: Sequence[str] = (),
        delta_path: str = "",
    ) -> BuildVerifyOutcome:
        return await _run_with_heartbeats(
            self._stage_executor.build_and_verify(
                repo_id,
                ticket_id,
                spec_id,
                pr_number,
                branch,
                base_head_sha,
                expected_contract_hash,
                provider,
                model,
                title,
                body,
                file_paths,
                delta_path,
            ),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    @activity.defn(name="review_changes")
    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
        provider: str | None = None,
    ) -> ReviewOutcome:
        return await _run_with_heartbeats(
            self._stage_executor.review_changes(repo_id, ticket_id, spec_id, pr_number, patch_sha256, provider),
            interval_seconds=self._heartbeat_interval_seconds,
        )

    @activity.defn(name="publish_and_mark_ready")
    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
        title: str = "",
    ) -> PublishOutcome:
        return await self._stage_executor.publish_and_mark_ready(
            repo_id, ticket_id, pr_number, branch, base_head_sha, patch_sha256, title
        )

    @activity.defn(name="publish_commit_statuses")
    async def publish_commit_statuses(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        head_sha: str,
        is_planned: bool,
    ) -> None:
        await self._stage_executor.publish_commit_statuses(repo_id, ticket_id, pr_number, head_sha, is_planned)

    @activity.defn(name="run_delta_archive")
    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        return await self._stage_executor.run_delta_archive(repo_id, repo_slug, keep_recent)

    @activity.defn(name="select_wave_candidates")
    async def select_wave_candidates(self, repo_id: int, max_batch_size: int = 15) -> WaveCandidateSelection:
        if self._state_store is None:
            raise RuntimeError("select_wave_candidates requires state_store on FactoryActivities.")
        self._assert_wave_repo_id(repo_id)
        return await select_disjoint_wave_tickets(
            self._state_store,
            self._lock_manager,
            repo_id=repo_id,
            max_batch_size=max_batch_size,
        )

    @activity.defn(name="execute_wave_merge")
    async def execute_wave_merge(
        self,
        repo_id: int,
        repo_slug: str,
        wave_prefix: str,
        ticket_ids: Sequence[int],
        check_baseline: bool = True,
        max_wave_calls: int | None = None,
    ) -> WaveMergeOutcome:
        if self._state_store is None or self._wave_merge_driver is None:
            raise RuntimeError("execute_wave_merge requires state_store and wave_merge_driver on FactoryActivities.")
        self._assert_wave_repo_id(repo_id)
        if self._wave_circuit_breaker is not None and self._wave_circuit_breaker.state != "closed":
            db_breaker = await self._state_store.get_circuit_breaker()
            if db_breaker.state == "closed":
                self._wave_circuit_breaker = WaveCircuitBreaker()
        return await _run_with_heartbeats(
            run_wave_merge_batch(
                self._state_store,
                self._wave_merge_driver,
                repo_id=repo_id,
                repo_slug=repo_slug,
                wave_prefix=wave_prefix,
                ticket_ids=ticket_ids,
                check_baseline=check_baseline,
                max_wave_calls=max_wave_calls,
                breaker=self._wave_circuit_breaker,
            ),
            interval_seconds=self._heartbeat_interval_seconds,
        )


def build_workers(
    client: Client,
    *,
    base_queue: str,
    providers: Mapping[str, ProviderConfig],
    activities: FactoryActivities,
    max_control_activities: int = 32,
    graceful_shutdown_timeout: timedelta = timedelta(seconds=30),
) -> list[Worker]:
    """Build control-plane and per-provider Temporal workers enforcing max_concurrent_runs."""
    if max_control_activities < 1:
        raise ValueError("max_control_activities must be >= 1.")
    workers: list[Worker] = [
        Worker(
            client,
            task_queue=base_queue,
            workflows=[SinglePRTicketWorkflow, DeltaArchiveWorkflow, WaveMergeWorkflow],
            activities=[
                activities.allocate_spec_id,
                activities.acquire_locks,
                activities.release_locks,
                activities.publish_and_mark_ready,
                activities.publish_commit_statuses,
                activities.run_delta_archive,
                activities.select_wave_candidates,
                activities.execute_wave_merge,
            ],
            max_concurrent_activities=max_control_activities,
            graceful_shutdown_timeout=graceful_shutdown_timeout,
        )
    ]
    seen_queues: dict[str, str] = {}
    for provider_name, provider_cfg in sorted(providers.items()):
        queue = provider_task_queue(provider_name, base_queue=base_queue)
        if queue in seen_queues:
            raise ValueError(f"Provider names '{seen_queues[queue]}' and '{provider_name}' collide on queue '{queue}'.")
        seen_queues[queue] = provider_name
        workers.append(
            Worker(
                client,
                task_queue=queue,
                activities=[
                    activities.run_exploration_spike,
                    activities.open_draft_spec_pr,
                    activities.build_and_verify,
                    activities.review_changes,
                ],
                max_concurrent_activities=provider_cfg.max_concurrent_runs,
                graceful_shutdown_timeout=graceful_shutdown_timeout,
            )
        )
    return workers


async def run_workers(
    temporal_cfg: TemporalConfig,
    *,
    providers: Mapping[str, ProviderConfig],
    activities: FactoryActivities,
    max_control_activities: int = 32,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Connect to Temporal and run all workers with graceful SIGTERM/SIGINT drain."""
    client = await Client.connect(temporal_cfg.address, namespace=temporal_cfg.namespace)
    workers = build_workers(
        client,
        base_queue=temporal_cfg.task_queue,
        providers=providers,
        activities=activities,
        max_control_activities=max_control_activities,
    )
    shutdown_event = stop_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_signals: list[signal.Signals] = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, shutdown_event.set)
            installed_signals.append(sig)
        except (NotImplementedError, RuntimeError):
            pass

    async def _watch_shutdown() -> None:
        await shutdown_event.wait()
        await asyncio.gather(*(worker.shutdown() for worker in workers), return_exceptions=True)

    watcher = asyncio.create_task(_watch_shutdown())
    try:
        async with asyncio.TaskGroup() as tg:
            for worker in workers:
                tg.create_task(worker.run())
    finally:
        for sig in installed_signals:
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(sig)
        if not watcher.done():
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
