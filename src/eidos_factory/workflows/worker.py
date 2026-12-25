"""Temporal worker daemon wiring control-plane and per-provider activity queues."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Protocol

from temporalio import activity
from temporalio.client import Client
from temporalio.worker import Worker

from eidos_factory.config.schema import ProviderConfig, TemporalConfig
from eidos_factory.db.repository import LockRequest
from eidos_factory.scheduler.locks import LockManager, _normalize_file_path
from eidos_factory.scheduler.spec_allocator import SpecIdAllocator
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


class StageExecutor(Protocol):
    """Pluggable executor for sandboxed planner, builder, reviewer, publisher, and archive stages."""

    async def run_exploration_spike(self, repo_id: int, ticket_id: int, spec_id: str, model: str) -> None: ...

    async def open_draft_spec_pr(
        self, repo_id: int, ticket_id: int, spec_id: str, title: str, model: str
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
        model: str,
    ) -> BuildVerifyOutcome: ...

    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
    ) -> ReviewOutcome: ...

    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
    ) -> PublishOutcome: ...

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult: ...


def _lock_request_from_scope(raw_scope: str) -> LockRequest:
    cleaned = raw_scope.strip()
    if cleaned.startswith(("CMP-", "CNT-", "CTR-", "CAP-", "DOM-", "POL-", "SYS-", "ARCH-")):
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
    ) -> None:
        self._spec_allocator = spec_allocator
        self._lock_manager = lock_manager
        self._stage_executor = stage_executor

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
    async def run_exploration_spike(self, repo_id: int, ticket_id: int, spec_id: str, model: str) -> None:
        await self._stage_executor.run_exploration_spike(repo_id, ticket_id, spec_id, model)

    @activity.defn(name="open_draft_spec_pr")
    async def open_draft_spec_pr(
        self, repo_id: int, ticket_id: int, spec_id: str, title: str, model: str
    ) -> DraftSpecPlan:
        return await self._stage_executor.open_draft_spec_pr(repo_id, ticket_id, spec_id, title, model)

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
        model: str,
    ) -> BuildVerifyOutcome:
        return await self._stage_executor.build_and_verify(
            repo_id, ticket_id, spec_id, pr_number, branch, base_head_sha, expected_contract_hash, model
        )

    @activity.defn(name="review_changes")
    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
    ) -> ReviewOutcome:
        return await self._stage_executor.review_changes(repo_id, ticket_id, spec_id, pr_number, patch_sha256)

    @activity.defn(name="publish_and_mark_ready")
    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
    ) -> PublishOutcome:
        return await self._stage_executor.publish_and_mark_ready(
            repo_id, ticket_id, pr_number, branch, base_head_sha, patch_sha256
        )

    @activity.defn(name="run_delta_archive")
    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        return await self._stage_executor.run_delta_archive(repo_id, repo_slug, keep_recent)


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
            workflows=[SinglePRTicketWorkflow, DeltaArchiveWorkflow],
            activities=[
                activities.allocate_spec_id,
                activities.acquire_locks,
                activities.release_locks,
                activities.publish_and_mark_ready,
                activities.run_delta_archive,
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
) -> None:
    """Connect to Temporal and run all control-plane and per-provider workers until cancelled."""
    client = await Client.connect(temporal_cfg.address, namespace=temporal_cfg.namespace)
    workers = build_workers(
        client,
        base_queue=temporal_cfg.task_queue,
        providers=providers,
        activities=activities,
        max_control_activities=max_control_activities,
    )
    async with asyncio.TaskGroup() as tg:
        for worker in workers:
            tg.create_task(worker.run())
