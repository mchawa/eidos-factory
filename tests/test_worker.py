"""Tests for Temporal FactoryActivities and per-provider worker queue construction."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from eidos_factory.config import ProviderConfig
from eidos_factory.db import InMemoryFactoryStateStore
from eidos_factory.scheduler import LockManager, SpecIdAllocator
from eidos_factory.workflows import (
    BuildVerifyOutcome,
    DeltaArchiveResult,
    DraftSpecPlan,
    FactoryActivities,
    PublishOutcome,
    ReviewOutcome,
    build_workers,
    provider_task_queue,
)


class _FakeStageExecutor:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def run_exploration_spike(self, repo_id: int, ticket_id: int, spec_id: str, model: str) -> None:
        self.calls.append(f"explore:{spec_id}")

    async def open_draft_spec_pr(
        self, repo_id: int, ticket_id: int, spec_id: str, title: str, model: str
    ) -> DraftSpecPlan:
        self.calls.append(f"draft:{spec_id}")
        return DraftSpecPlan(pr_number=7, branch="factory/t1", head_sha="h1", contract_hash="a" * 64)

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
        self.calls.append("build")
        return BuildVerifyOutcome(ok=True, patch_sha256="p1")

    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
    ) -> ReviewOutcome:
        self.calls.append("review")
        return ReviewOutcome(approved=True)

    async def publish_and_mark_ready(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int | None,
        branch: str,
        base_head_sha: str,
        patch_sha256: str,
    ) -> PublishOutcome:
        self.calls.append("publish")
        return PublishOutcome(pr_number=7, head_sha="h2")

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        self.calls.append("archive")
        return DeltaArchiveResult(archived_count=2, pr_number=19)


def test_factory_activities_and_provider_worker_queues(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-WORKER-PROVIDER-SEMAPHORE: control worker + per-provider workers capped by max_concurrent_runs."""
    from eidos_factory.workflows import worker as worker_mod

    store = InMemoryFactoryStateStore()
    executor = _FakeStageExecutor()
    acts = FactoryActivities(
        spec_allocator=SpecIdAllocator(store),
        lock_manager=LockManager(store),
        stage_executor=executor,
    )

    async def _run() -> None:
        dlt_id = await acts.allocate_spec_id(1, "DLT", year=2026)
        assert dlt_id == "DLT-2026-001"
        with pytest.raises(ValueError, match="Unsupported spec prefix"):
            await acts.allocate_spec_id(1, "BAD")

        acq = await acts.acquire_locks(1, 10, ["src/a.py", "CMP-LEDGER"])
        assert acq.acquired is True
        active_kinds = {r.scope_key: r.scope_kind for r in await store.list_active_locks(1)}
        assert active_kinds == {"src/a.py": "file_path", "CMP-LEDGER": "entity_direct"}
        assert await acts.release_locks(1, 10) == 2

        await acts.run_exploration_spike(1, 10, "EXP-2026-001", "claude")
        assert (await acts.open_draft_spec_pr(1, 10, dlt_id, "Title", "claude")).pr_number == 7
        assert (await acts.build_and_verify(1, 10, dlt_id, 7, "b", "h1", "a" * 64, "claude")).ok is True
        assert (await acts.review_changes(1, 10, dlt_id, 7, "p1")).approved is True
        assert (await acts.publish_and_mark_ready(1, 10, 7, "b", "h1", "p1")).head_sha == "h2"
        assert (await acts.run_delta_archive(1, "mchawa/demo", 15)).archived_count == 2
        assert executor.calls == ["explore:EXP-2026-001", f"draft:{dlt_id}", "build", "review", "publish", "archive"]

    asyncio.run(_run())

    captured: list[dict[str, Any]] = []

    class _FakeWorker:
        def __init__(self, client: Any, **kwargs: Any) -> None:
            captured.append(kwargs)

    monkeypatch.setattr(worker_mod, "Worker", _FakeWorker)
    fake_client: Any = object()
    workers = build_workers(
        fake_client,
        base_queue="eidos-factory",
        providers={
            "anthropic": ProviderConfig(apiKeyEnv="ANTHROPIC_API_KEY", maxConcurrentRuns=12),
            "openai": ProviderConfig(apiKeyEnv="OPENAI_API_KEY", maxConcurrentRuns=30),
        },
        activities=acts,
        max_control_activities=16,
    )
    assert len(workers) == 3
    by_queue = {entry["task_queue"]: entry for entry in captured}
    assert by_queue["eidos-factory"]["max_concurrent_activities"] == 16
    assert by_queue[provider_task_queue("anthropic")]["max_concurrent_activities"] == 12
    assert by_queue[provider_task_queue("openai")]["max_concurrent_activities"] == 30
    privileged = {"allocate_spec_id", "acquire_locks", "release_locks", "publish_and_mark_ready", "run_delta_archive"}
    for prov in ("anthropic", "openai"):
        names = {fn.__name__ for fn in by_queue[provider_task_queue(prov)]["activities"]}
        assert privileged.isdisjoint(names)

    with pytest.raises(ValueError, match="max_control_activities"):
        build_workers(fake_client, base_queue="q", providers={}, activities=acts, max_control_activities=0)
    with pytest.raises(ValueError, match="collide"):
        build_workers(
            fake_client,
            base_queue="q",
            providers={
                "my_llm": ProviderConfig(apiKeyEnv="OPENAI_API_KEY"),
                "my-llm": ProviderConfig(apiKeyEnv="OPENAI_API_KEY"),
            },
            activities=acts,
        )

    # TaskGroup cancels sibling workers when one worker crashes.
    cancelled: list[str] = []

    seen_control_limits: list[int] = []

    class _CrashingWorker:
        def __init__(self, client: Any, **kwargs: Any) -> None:
            self.queue = kwargs["task_queue"]
            if self.queue == "q":
                seen_control_limits.append(kwargs["max_concurrent_activities"])

        async def run(self) -> None:
            if self.queue == "q":
                await asyncio.sleep(0.01)
                raise RuntimeError("boom")
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.append(self.queue)
                raise

    class _FakeClientConn:
        @classmethod
        async def connect(cls, address: str, *, namespace: str) -> Any:
            return object()

    from eidos_factory.config import TemporalConfig

    monkeypatch.setattr(worker_mod, "Worker", _CrashingWorker)
    monkeypatch.setattr(worker_mod, "Client", _FakeClientConn)
    with pytest.raises(ExceptionGroup):
        asyncio.run(
            worker_mod.run_workers(
                TemporalConfig(address="localhost:7233", namespace="default", taskQueue="q"),
                providers={"openai": ProviderConfig(apiKeyEnv="OPENAI_API_KEY", maxConcurrentRuns=2)},
                activities=acts,
                max_control_activities=7,
            )
        )
    assert seen_control_limits == [7]
    assert cancelled == [provider_task_queue("openai", base_queue="q")]
