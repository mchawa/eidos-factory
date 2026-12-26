"""Tests for Temporal FactoryActivities and per-provider worker queue construction."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from factory_core.config import ProviderConfig
from factory_core.db import InMemoryFactoryStateStore
from factory_core.scheduler import LockManager, SpecIdAllocator
from worker import (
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

    async def triage_ticket(
        self,
        repo_id: int,
        ticket_id: int,
        title: str,
        body: str,
        agent_spec: Any,
    ) -> Any:
        from factory_core.contracts import TriageOutcome

        self.calls.append(f"triage:{agent_spec.provider_name}")
        return TriageOutcome(ok=True, summary="triaged")

    async def run_exploration_spike(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
        agent_spec: Any = None,
    ) -> None:
        self.calls.append(f"explore:{spec_id}:{provider}")

    async def open_draft_spec_pr(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str,
        title: str,
        body: str,
        provider: str,
        model: str,
        agent_spec: Any = None,
    ) -> DraftSpecPlan:
        self.calls.append(f"draft:{spec_id}:{provider}")
        return DraftSpecPlan(
            pr_number=7,
            branch="factory/t1",
            head_sha="h1",
            contract_hash="a" * 64,
            delta_path="eidos/deltas/dlt-2026-001.md",
        )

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
        file_paths: Any = (),
        delta_path: str = "",
        agent_spec: Any = None,
    ) -> BuildVerifyOutcome:
        self.calls.append(f"build:{provider}")
        return BuildVerifyOutcome(ok=True, patch_sha256="p1")

    async def review_changes(
        self,
        repo_id: int,
        ticket_id: int,
        spec_id: str | None,
        pr_number: int | None,
        patch_sha256: str,
        provider: str | None = None,
        agent_spec: Any = None,
    ) -> ReviewOutcome:
        self.calls.append(f"review:{provider}")
        return ReviewOutcome(approved=True)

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
        self.calls.append("publish")
        return PublishOutcome(pr_number=7, head_sha="h2")

    async def publish_commit_statuses(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        head_sha: str,
        is_planned: bool,
    ) -> None:
        self.calls.append(f"statuses:{is_planned}")

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        self.calls.append("archive")
        return DeltaArchiveResult(archived_count=2, pr_number=19)


def test_factory_activities_and_provider_worker_queues(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-WORKER-PROVIDER-SEMAPHORE: control worker + per-provider workers capped by max_concurrent_runs."""
    from worker.activities import worker as worker_mod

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

        acq = await acts.acquire_locks(
            1, 10, ["src/a.py", "CMP-LEDGER", "POL-ZERO-LLM-SDKS", "INV-WORKFLOW-RELEASES-LOCKS", "blast:CNT-API"]
        )
        assert acq.acquired is True
        active_by_key = {r.scope_key: (r.scope_kind, r.operation) for r in await store.list_active_locks(1)}
        assert active_by_key == {
            "src/a.py": ("file_path", "modify"),
            "CMP-LEDGER": ("entity_direct", "modify"),
            "POL-ZERO-LLM-SDKS": ("entity_direct", "modify"),
            "INV-WORKFLOW-RELEASES-LOCKS": ("entity_direct", "modify"),
            "CNT-API": ("entity_blast_radius", "read_guard"),
        }
        assert await acts.release_locks(1, 10) == 5

        await acts.run_exploration_spike(1, 10, "EXP-2026-001", "Spike", "Details", "anthropic", "claude")
        assert (await acts.open_draft_spec_pr(1, 10, dlt_id, "Title", "Body", "anthropic", "claude")).pr_number == 7
        assert (
            await acts.build_and_verify(1, 10, dlt_id, 7, "b", "h1", "a" * 64, "anthropic", "claude", "Title", "Body")
        ).ok is True
        assert (await acts.review_changes(1, 10, dlt_id, 7, "p1", "openai")).approved is True
        assert (await acts.publish_and_mark_ready(1, 10, 7, "b", "h1", "p1", "Title")).head_sha == "h2"
        await acts.publish_commit_statuses(1, 10, 7, "h2", True)
        assert (await acts.run_delta_archive(1, "mchawa/demo", 15)).archived_count == 2
        assert executor.calls == [
            "explore:EXP-2026-001:anthropic",
            f"draft:{dlt_id}:anthropic",
            "build:anthropic",
            "review:openai",
            "publish",
            "statuses:True",
            "archive",
        ]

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
    privileged = {
        "allocate_spec_id",
        "acquire_locks",
        "release_locks",
        "publish_and_mark_ready",
        "publish_commit_statuses",
        "run_delta_archive",
    }
    assert privileged <= {fn.__name__ for fn in by_queue["eidos-factory"]["activities"]}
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

        async def shutdown(self) -> None:
            return None

    class _FakeClientConn:
        @classmethod
        async def connect(cls, address: str, *, namespace: str) -> Any:
            return object()

    from factory_core.config import TemporalConfig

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

    # Graceful shutdown via stop_event calls worker.shutdown() on all workers cleanly (H10).
    shut_down: list[str] = []

    class _GracefulWorker:
        def __init__(self, client: Any, **kwargs: Any) -> None:
            self.queue = kwargs["task_queue"]
            self._done = asyncio.Event()

        async def run(self) -> None:
            await self._done.wait()

        async def shutdown(self) -> None:
            shut_down.append(self.queue)
            self._done.set()

    monkeypatch.setattr(worker_mod, "Worker", _GracefulWorker)

    async def _test_graceful() -> None:
        stop_ev = asyncio.Event()
        loop = asyncio.get_running_loop()
        loop.call_later(0.02, stop_ev.set)
        await worker_mod.run_workers(
            TemporalConfig(address="localhost:7233", namespace="default", taskQueue="q"),
            providers={"openai": ProviderConfig(apiKeyEnv="OPENAI_API_KEY", maxConcurrentRuns=2)},
            activities=acts,
            stop_event=stop_ev,
        )

    asyncio.run(_test_graceful())
    assert set(shut_down) == {"q", provider_task_queue("openai", base_queue="q")}
