"""End-to-end tests for WaveMergeWorkflow, GitWaveMergeDriver, Temporal sandbox safety, and breaker persistence."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import pytest
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

from factory_core.db import InMemoryFactoryStateStore, LockRequest, TicketRecord
from factory_core.metrics import WaveCircuitBreaker
from factory_core.scheduler import LockManager, SpecIdAllocator
from worker import (
    BuildVerifyOutcome,
    DeltaArchiveResult,
    DraftSpecPlan,
    FactoryActivities,
    GitWaveMergeDriver,
    PublishOutcome,
    ReviewOutcome,
    WaveCandidateSelection,
    WaveMergeInput,
    WaveMergeOutcome,
    WaveMergeWorkflow,
    run_wave_merge_batch,
    select_disjoint_wave_tickets,
)


class _DummyStageExecutor:
    async def triage_ticket(
        self,
        repo_id: int,
        ticket_id: int,
        title: str,
        body: str,
        agent_spec: Any,
    ) -> Any:
        raise NotImplementedError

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
        return None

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
        raise NotImplementedError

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
        agent_spec: Any = None,
    ) -> BuildVerifyOutcome:
        raise NotImplementedError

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
        raise NotImplementedError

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
        raise NotImplementedError

    async def publish_commit_statuses(
        self,
        repo_id: int,
        ticket_id: int,
        pr_number: int,
        head_sha: str,
        is_planned: bool,
    ) -> None:
        return None

    async def run_delta_archive(self, repo_id: int, repo_slug: str, keep_recent: int) -> DeltaArchiveResult:
        raise NotImplementedError


class _StubWaveDriver:
    def __init__(self, *, culprits: Iterable[int] = (), baseline_ok: bool = True) -> None:
        self._culprits = set(culprits)
        self._baseline_ok = baseline_ok
        self.calls: list[tuple[str, tuple[int, ...]]] = []

    async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
        batch = tuple(ticket_ids)
        self.calls.append((wave_branch, batch))
        if not batch:
            return self._baseline_ok
        return not any(tid in self._culprits for tid in batch)


def _init_git_repo(repo_dir: Path) -> None:
    def _git(*args: str) -> None:
        res = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr

    repo_dir.mkdir(parents=True, exist_ok=True)
    _git("init", "-b", "main")
    _git("config", "user.name", "tester")
    _git("config", "user.email", "tester@example.com")
    (repo_dir / "base.txt").write_text("base\n", encoding="utf-8")
    _git("add", "-A")
    _git("commit", "-m", "init")


def _create_branch_commit(repo_dir: Path, branch: str, filename: str, content: str) -> None:
    def _git(*args: str) -> None:
        res = subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr

    _git("checkout", "-q", "main")
    _git("checkout", "-q", "-B", branch)
    (repo_dir / filename).write_text(content, encoding="utf-8")
    _git("add", "-A")
    _git("commit", "-m", f"commit on {branch}")
    _git("checkout", "-q", "main")


def _check_sandbox_prepare() -> None:
    from temporalio.workflow import _Definition

    runner = SandboxedWorkflowRunner()
    defn = _Definition.must_from_class(WaveMergeWorkflow)
    runner.prepare_workflow(defn)


@pytest.mark.invariant
def test_wave_merge_workflow_selects_bisects_and_updates_state() -> None:
    """Verify INV-WAVE-WORKFLOW-END-TO-END: sandbox safety, disjoint selection, bisection, ticket/lock/wave updates, and breaker trip."""

    async def _run() -> None:
        _check_sandbox_prepare()
        store = InMemoryFactoryStateStore()
        lock_mgr = LockManager(store)

        # Seed 3 awaiting_merge tickets + 1 active building ticket holding CMP-SHARED
        for tid, prio in ((1, 10), (2, 20), (3, 30), (4, 5)):
            store.seed_ticket(
                TicketRecord(
                    id=tid,
                    repo_id=1,
                    title=f"Ticket {tid}",
                    body="Body",
                    mode="planned",
                    state="awaiting_merge" if tid in (1, 2, 3) else "building",
                    priority=prio,
                    branch_name=f"factory/ticket-{tid}",
                )
            )
        # Ticket 1 owns CMP-A, Ticket 2 owns CMP-B, Ticket 3 conflicts with active building ticket 4 on CMP-SHARED
        assert (await lock_mgr.acquire(1, 1, [LockRequest("entity_direct", "CMP-A", "modify")])).acquired is True
        assert (await lock_mgr.acquire(1, 2, [LockRequest("entity_direct", "CMP-B", "modify")])).acquired is True
        assert (await lock_mgr.acquire(1, 4, [LockRequest("entity_direct", "CMP-SHARED", "modify")])).acquired is True
        # Ticket 3 tries CMP-SHARED -> declared (conflicting with ticket 4)
        assert (await lock_mgr.acquire(1, 3, [LockRequest("entity_direct", "CMP-SHARED", "modify")])).acquired is False

        selection = await select_disjoint_wave_tickets(store, lock_mgr, repo_id=1, max_batch_size=15)
        assert selection == WaveCandidateSelection(allowed=True, ticket_ids=(1, 2))

        # Execute wave where ticket 2 is a culprit: ticket 1 merges and releases locks; ticket 2 is isolated as blocked+missed_conflict
        driver = _StubWaveDriver(culprits={2})
        breaker = WaveCircuitBreaker(window_size=4, min_events=2, failure_rate_threshold=0.5)
        activities = FactoryActivities(
            spec_allocator=SpecIdAllocator(store),
            lock_manager=lock_mgr,
            stage_executor=_DummyStageExecutor(),
            state_store=store,
            wave_merge_driver=driver,
            wave_circuit_breaker=breaker,
        )
        act_sel = await activities.select_wave_candidates(1, 15)
        assert act_sel.ticket_ids == (1, 2)

        outcome: WaveMergeOutcome = await activities.execute_wave_merge(
            1,
            "mchawa/eidos-factory",
            "eidos/wave",
            list(act_sel.ticket_ids),
            True,
            None,
        )
        assert outcome.state == "partial"
        assert outcome.merged_ticket_ids == (1,)
        assert outcome.culprit_ticket_ids == (2,)
        assert outcome.batch_id is not None

        t1 = await store.fetch_ticket(1)
        t2 = await store.fetch_ticket(2)
        assert t1 is not None and t1.state == "merged" and t1.merged_at is not None
        assert t2 is not None and t2.state == "blocked" and t2.missed_conflict is True
        assert await store.list_ticket_locks(1, active_only=True) == []
        assert await store.list_ticket_locks(2, active_only=True) == []

        # Failure rate 1/2 (50% >= 50% threshold with min_events=2) trips the persisted circuit breaker!
        persisted_breaker = await store.get_circuit_breaker()
        assert persisted_breaker.state == "open"
        assert persisted_breaker.manual_override is False
        assert await store.is_dispatch_allowed() is False

        # Subsequent selection respects open persisted circuit breaker
        blocked_sel = await select_disjoint_wave_tickets(store, lock_mgr, repo_id=1, max_batch_size=15)
        assert blocked_sel.allowed is False and blocked_sel.ticket_ids == ()

        # Baseline CI failure aborts wave without falsely blaming tickets and trips breaker
        await store.set_circuit_breaker(state="closed", manual_override=False, reason="reset", updated_by="ops")
        store.seed_ticket(
            TicketRecord(
                id=5,
                repo_id=1,
                title="Healthy PR",
                body="Body",
                mode="direct",
                state="awaiting_merge",
                branch_name="factory/ticket-5",
            )
        )
        bad_baseline_driver = _StubWaveDriver(culprits={5}, baseline_ok=False)
        aborted = await run_wave_merge_batch(
            store,
            bad_baseline_driver,
            repo_id=1,
            repo_slug="mchawa/eidos-factory",
            wave_prefix="eidos/wave",
            ticket_ids=[5],
            check_baseline=True,
        )
        assert aborted.state == "aborted"
        assert aborted.culprit_ticket_ids == ()
        t5 = await store.fetch_ticket(5)
        assert t5 is not None and t5.state == "awaiting_merge"
        assert (await store.get_circuit_breaker()).state == "open"

    asyncio.run(_run())


def test_git_wave_merge_driver_real_branches_and_conflict_bisection(tmp_path: Path) -> None:
    """Exercise GitWaveMergeDriver against a real local git repository with clean and conflicting branches."""
    repo_dir = tmp_path / "repo"
    _init_git_repo(repo_dir)
    _create_branch_commit(repo_dir, "factory/ticket-10", "a.txt", "clean a\n")
    _create_branch_commit(repo_dir, "factory/ticket-11", "b.txt", "clean b\n")
    _create_branch_commit(repo_dir, "factory/ticket-12", "base.txt", "conflict version 1\n")

    # Advance main on base.txt so ticket-12 has a real merge conflict
    subprocess.run(["git", "-C", str(repo_dir), "checkout", "-q", "main"], check=True)
    (repo_dir / "base.txt").write_text("main diverged\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo_dir), "commit", "-q", "-m", "main diverge"], check=True)

    store = InMemoryFactoryStateStore()
    for tid in (10, 11, 12):
        store.seed_ticket(
            TicketRecord(
                id=tid,
                repo_id=1,
                title=f"T{tid}",
                body="",
                mode="direct",
                state="awaiting_merge",
                branch_name=f"factory/ticket-{tid}",
            )
        )

    fast_forwarded: list[tuple[str, tuple[int, ...]]] = []

    def _on_ff(clone_dir: Path, wave_branch: str, tids: Sequence[int]) -> bool:
        assert (clone_dir / "base.txt").is_file()
        fast_forwarded.append((wave_branch, tuple(tids)))
        return True

    driver = GitWaveMergeDriver(
        repo_path=repo_dir,
        base_ref="main",
        state_store=store,
        ci_verifier=lambda _clone: True,
        fast_forward_target=_on_ff,
    )

    async def _run() -> None:
        outcome = await run_wave_merge_batch(
            store,
            driver,
            repo_id=1,
            repo_slug="mchawa/demo",
            wave_prefix="eidos/wave",
            ticket_ids=[10, 11, 12],
            check_baseline=True,
        )
        assert outcome.state == "partial"
        assert set(outcome.merged_ticket_ids) == {10, 11}
        assert outcome.culprit_ticket_ids == (12,)
        assert fast_forwarded
        t10 = await store.fetch_ticket(10)
        t11 = await store.fetch_ticket(11)
        assert t10 is not None and t10.state == "merged"
        assert t11 is not None and t11.state == "merged"
        t12 = await store.fetch_ticket(12)
        assert t12 is not None and t12.state == "blocked" and t12.missed_conflict is True

    asyncio.run(_run())


def test_wave_merge_workflow_body_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise WaveMergeWorkflow.run orchestration paths (empty, breaker_open, merged)."""
    from temporalio import workflow as wf_mod

    async def _run_case(selection: WaveCandidateSelection, merge_outcome: WaveMergeOutcome | None) -> WaveMergeOutcome:
        async def _fake_execute_activity(name: str, *args: object, **kwargs: object) -> object:
            if name == "select_wave_candidates":
                return selection
            if name == "execute_wave_merge":
                assert merge_outcome is not None
                return merge_outcome
            raise AssertionError(f"Unexpected activity: {name}")

        monkeypatch.setattr(wf_mod, "execute_activity", _fake_execute_activity)
        wf = WaveMergeWorkflow()
        return await wf.run(WaveMergeInput(repo_id=1, repo_slug="mchawa/demo", max_batch_size=5))

    async def _run() -> None:
        open_res = await _run_case(WaveCandidateSelection(allowed=False, reason="Breaker open"), None)
        assert open_res.state == "breaker_open"

        empty_res = await _run_case(WaveCandidateSelection(allowed=True, ticket_ids=()), None)
        assert empty_res.state == "empty"

        merged_expected = WaveMergeOutcome(
            batch_id=7,
            selected_ticket_ids=(1, 2),
            merged_ticket_ids=(1, 2),
            culprit_ticket_ids=(),
            wave_calls=1,
            state="merged",
        )
        merged_res = await _run_case(WaveCandidateSelection(allowed=True, ticket_ids=(1, 2)), merged_expected)
        assert merged_res == merged_expected

        with pytest.raises(ValueError, match="max_batch_size"):
            await WaveMergeWorkflow().run(WaveMergeInput(repo_id=1, repo_slug="mchawa/demo", max_batch_size=0))

    asyncio.run(_run())


def test_wave_driver_and_batch_edge_cases(tmp_path: Path) -> None:
    """Cover empty/breaker-open/baseline-failure/all-culprit wave batches and invalid Git branch refs."""
    repo_dir = tmp_path / "edge-repo"
    _init_git_repo(repo_dir)

    store = InMemoryFactoryStateStore()
    store.seed_ticket(TicketRecord(id=1, repo_id=1, title="T1", body="", mode="direct", state="awaiting_merge"))
    store.seed_ticket(TicketRecord(id=2, repo_id=1, title="T2", body="", mode="direct", state="awaiting_merge"))

    class _AlwaysFailDriver:
        async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
            return False

    async def _run() -> None:
        # 1. Empty ticket list -> state == "empty"
        empty_out = await run_wave_merge_batch(
            store,
            _AlwaysFailDriver(),
            repo_id=1,
            repo_slug="mchawa/edge",
            wave_prefix="eidos/wave",
            ticket_ids=[],
        )
        assert empty_out.state == "empty" and empty_out.batch_id is None

        # 2. Baseline failure aborts wave and trips persistent circuit breaker
        base_fail = await run_wave_merge_batch(
            store,
            _AlwaysFailDriver(),
            repo_id=1,
            repo_slug="mchawa/edge",
            wave_prefix="eidos/wave",
            ticket_ids=[1, 2],
            check_baseline=True,
        )
        assert base_fail.state == "aborted"
        assert "baseline" in base_fail.error.lower()
        assert await store.is_dispatch_allowed() is False

        # 3. Subsequent wave while breaker open returns breaker_open immediately
        blocked_out = await run_wave_merge_batch(
            store,
            _AlwaysFailDriver(),
            repo_id=1,
            repo_slug="mchawa/edge",
            wave_prefix="eidos/wave",
            ticket_ids=[1],
        )
        assert blocked_out.state == "breaker_open"

        # 4. Reset breaker and test all-culprit wave (check_baseline=False) -> aborted
        # Single culprit in 1-ticket wave with default stateless breaker does NOT trip global breaker (min_events=5 floor).
        await store.set_circuit_breaker(state="closed", manual_override=False, failure_rate=0.0)
        all_bad = await run_wave_merge_batch(
            store,
            _AlwaysFailDriver(),
            repo_id=1,
            repo_slug="mchawa/edge",
            wave_prefix="eidos/wave",
            ticket_ids=[1],
            check_baseline=False,
        )
        assert all_bad.state == "aborted" and all_bad.culprit_ticket_ids == (1,)
        assert await store.is_dispatch_allowed() is True

        # 5. GitWaveMergeDriver fails closed when neither fast_forward_target nor forge_broker is supplied
        with pytest.raises(ValueError, match="fast_forward_target or forge_broker"):
            GitWaveMergeDriver(repo_path=repo_dir, base_ref="main", state_store=store)

        # 6. GitWaveMergeDriver rejects missing branch, unsafe branch ref, or unsafe wave_branch
        noop_ff = lambda _c, _b, _t: True  # noqa: E731
        driver_missing = GitWaveMergeDriver(
            repo_path=repo_dir, base_ref="main", state_store=store, fast_forward_target=noop_ff
        )
        assert await driver_missing.try_merge_wave("eidos/wave-x", [1]) is False
        assert await driver_missing.try_merge_wave("--bad-wave", []) is False

        driver_bad_ref = GitWaveMergeDriver(
            repo_path=repo_dir,
            base_ref="main",
            branch_resolver=lambda _tid: "--upload-pack=evil",
            fast_forward_target=noop_ff,
        )
        assert await driver_bad_ref.try_merge_wave("eidos/wave-x", [1]) is False

        # 7. GitWaveMergeDriver baseline check with ci_verifier failing returns False
        driver_ci_fail = GitWaveMergeDriver(
            repo_path=repo_dir,
            base_ref="main",
            ci_verifier=lambda _clone: False,
            fast_forward_target=noop_ff,
        )
        assert await driver_ci_fail.try_merge_wave("eidos/wave-base", []) is False

    asyncio.run(_run())


def test_wave_merge_hardening_breaker_cancellation_and_forge_landing(tmp_path: Path) -> None:
    """Verify audit fixes: remote fetch + forge_broker.merge_pr, cancellation cleanup, cancelled-ticket skip, terminal partial batch, and breaker safety."""
    from typing import Any, cast

    from factory_core.forge_broker import ForgeBrokerError, PullRequestRef

    # 1. Real bare upstream remote + shallow local checkout: remote PR branch does NOT exist locally,
    #    fetch_remote=True fetches it and lands via forge_broker.merge_pr(expected_sha=...).
    bare_remote = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare_remote)], check=True, capture_output=True)
    seed_dir = tmp_path / "seed"
    _init_git_repo(seed_dir)
    subprocess.run(["git", "-C", str(seed_dir), "remote", "add", "origin", str(bare_remote)], check=True)
    subprocess.run(["git", "-C", str(seed_dir), "push", "-q", "-u", "origin", "main"], check=True)

    # Worker's local clone knows only main (NOT the remote PR branch created later!)
    worker_checkout = tmp_path / "worker-repo"
    subprocess.run(["git", "clone", "-q", str(bare_remote), str(worker_checkout)], check=True)

    # Push a remote PR branch strictly to bare_remote without touching worker_checkout
    _create_branch_commit(seed_dir, "factory/remote-pr-20", "remote_ok.txt", "hello remote\n")
    remote_sha = subprocess.run(
        ["git", "-C", str(seed_dir), "rev-parse", "factory/remote-pr-20"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(seed_dir), "push", "-q", "origin", "factory/remote-pr-20"], check=True)

    merged_prs: list[tuple[int, str]] = []

    class _FakeMergeBroker:
        forge = "github"

        def __init__(self, fail_pr: int | None = None) -> None:
            self.fail_pr = fail_pr

        async def merge_pr(
            self,
            pr: PullRequestRef,
            *,
            expected_sha: str,
            method: str = "squash",
            delete_branch: bool = True,
        ) -> str:
            if self.fail_pr == pr.number:
                raise ForgeBrokerError("head moved")
            merged_prs.append((pr.number, expected_sha))
            return "deadbeef" * 5

    store = InMemoryFactoryStateStore()
    store.seed_ticket(
        TicketRecord(
            id=20,
            repo_id=1,
            title="Remote PR",
            body="",
            mode="planned",
            state="awaiting_merge",
            pr_number=200,
            branch_name="factory/remote-pr-20",
        )
    )
    # Cancelled ticket must NOT be merged even if included in ticket_ids
    store.seed_ticket(
        TicketRecord(
            id=21,
            repo_id=1,
            title="Cancelled PR",
            body="",
            mode="planned",
            state="cancelled",
            pr_number=201,
            branch_name="factory/cancelled-21",
        )
    )

    async def _run() -> None:
        broker_driver = GitWaveMergeDriver(
            repo_path=worker_checkout,
            base_ref="origin/main",
            state_store=store,
            forge_broker=cast(Any, _FakeMergeBroker()),
            repo_owner="mchawa",
            repo_name="demo",
            fetch_remote=True,
        )
        outcome = await run_wave_merge_batch(
            store,
            broker_driver,
            repo_id=1,
            repo_slug="mchawa/demo",
            wave_prefix="eidos/wave",
            ticket_ids=[20, 21],
            check_baseline=True,
        )
        assert outcome.state == "merged"
        assert outcome.selected_ticket_ids == (20,)
        assert outcome.merged_ticket_ids == (20,)
        assert merged_prs == [(200, remote_sha)]
        t21 = await store.fetch_ticket(21)
        assert t21 is not None and t21.state == "cancelled"

        # 2. Partial wave writes terminal wave_batches.state == "merged" (no active_waves leak)
        store.seed_ticket(TicketRecord(id=30, repo_id=1, title="Good", body="", mode="direct", state="awaiting_merge"))
        store.seed_ticket(TicketRecord(id=31, repo_id=1, title="Bad", body="", mode="direct", state="awaiting_merge"))
        partial = await run_wave_merge_batch(
            store,
            _StubWaveDriver(culprits={31}),
            repo_id=1,
            repo_slug="mchawa/demo",
            wave_prefix="eidos/wave",
            ticket_ids=[30, 31],
            check_baseline=True,
        )
        assert partial.state == "partial" and partial.batch_id is not None
        batches = await store.list_wave_batches(repo_id=1)
        batch_map = {b.id: b for b in batches}
        assert batch_map[partial.batch_id].state == "merged"

        # 3. Breaker safety: never auto-close an already-open DB breaker, preserve manual_override,
        #    and sync in-memory WaveCircuitBreaker after an operator DB reset.
        store.seed_ticket(TicketRecord(id=40, repo_id=1, title="Clean", body="", mode="direct", state="awaiting_merge"))

        class _TripMidFlightDriver:
            async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
                if ticket_ids:
                    await store.set_circuit_breaker(
                        state="open",
                        manual_override=True,
                        failure_rate=0.0,
                        reason="manual operator stop",
                        updated_by="ops-alice",
                    )
                return True

        await run_wave_merge_batch(
            store,
            _TripMidFlightDriver(),
            repo_id=1,
            repo_slug="mchawa/demo",
            wave_prefix="eidos/wave",
            ticket_ids=[40],
            check_baseline=True,
        )
        cb_after = await store.get_circuit_breaker()
        assert cb_after.state == "open" and cb_after.manual_override is True
        assert cb_after.reason == "manual operator stop" and cb_after.updated_by == "ops-alice"

        # Stale open in-memory breaker is synced/reset when DB breaker was reset by operator
        await store.set_circuit_breaker(state="closed", manual_override=False, failure_rate=0.0, updated_by="ops")
        stale_mem_cb = WaveCircuitBreaker(window_size=4, min_events=2, failure_rate_threshold=0.5)
        stale_mem_cb.record_outcome(False)
        stale_mem_cb.record_outcome(False)
        assert stale_mem_cb.state == "open"
        store.seed_ticket(
            TicketRecord(id=41, repo_id=1, title="Clean2", body="", mode="direct", state="awaiting_merge")
        )
        await run_wave_merge_batch(
            store,
            _StubWaveDriver(culprits=set()),
            repo_id=1,
            repo_slug="mchawa/demo",
            wave_prefix="eidos/wave",
            ticket_ids=[41],
            check_baseline=True,
            breaker=stale_mem_cb,
        )
        assert (await store.get_circuit_breaker()).state == "closed"

        # 4. Mid-flight asyncio.CancelledError reverts merging tickets to awaiting_merge and aborts batch
        store.seed_ticket(
            TicketRecord(id=50, repo_id=1, title="CancelMe", body="", mode="direct", state="awaiting_merge")
        )

        class _CancellingDriver:
            async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
                raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await run_wave_merge_batch(
                store,
                _CancellingDriver(),
                repo_id=1,
                repo_slug="mchawa/demo",
                wave_prefix="eidos/wave",
                ticket_ids=[50],
                check_baseline=True,
            )
        t50 = await store.fetch_ticket(50)
        assert t50 is not None and t50.state == "awaiting_merge"
        latest_batch = (await store.list_wave_batches(repo_id=1))[0]
        assert latest_batch.state == "aborted"

        # 5. Mid-landing CancelledError & partial ForgeBrokerError preserve already-merged PRs and release locks
        _create_branch_commit(seed_dir, "factory/remote-pr-60", "p60.txt", "p60\n")
        _create_branch_commit(seed_dir, "factory/remote-pr-61", "p61.txt", "p61\n")
        subprocess.run(["git", "-C", str(seed_dir), "push", "-q", "origin", "factory/remote-pr-60"], check=True)
        subprocess.run(["git", "-C", str(seed_dir), "push", "-q", "origin", "factory/remote-pr-61"], check=True)

        lock_mgr = LockManager(store)
        for tid, pr_no in ((60, 600), (61, 601)):
            store.seed_ticket(
                TicketRecord(
                    id=tid,
                    repo_id=1,
                    title=f"PR {tid}",
                    body="",
                    mode="planned",
                    state="awaiting_merge",
                    pr_number=pr_no,
                    branch_name=f"factory/remote-pr-{tid}",
                )
            )
            assert (await lock_mgr.acquire(1, tid, [LockRequest("entity_direct", f"CMP-P{tid}", "modify")])).acquired

        partial_broker = _FakeMergeBroker(fail_pr=601)
        partial_driver = GitWaveMergeDriver(
            repo_path=worker_checkout,
            base_ref="origin/main",
            state_store=store,
            forge_broker=cast(Any, partial_broker),
            repo_owner="mchawa",
            repo_name="demo",
            fetch_remote=True,
        )
        partial_err_out = await run_wave_merge_batch(
            store,
            partial_driver,
            repo_id=1,
            repo_slug="mchawa/demo",
            wave_prefix="eidos/wave",
            ticket_ids=[60, 61],
            check_baseline=True,
        )
        assert partial_err_out.state == "aborted"
        assert partial_err_out.merged_ticket_ids == (60,)
        t60 = await store.fetch_ticket(60)
        t61 = await store.fetch_ticket(61)
        assert t60 is not None and t60.state == "merged"
        assert t61 is not None and t61.state == "awaiting_merge"
        assert await store.list_ticket_locks(60, active_only=True) == []

        # Mid-landing CancelledError on second PR keeps first PR merged with locks released
        _create_branch_commit(seed_dir, "factory/remote-pr-62", "p62.txt", "p62\n")
        _create_branch_commit(seed_dir, "factory/remote-pr-63", "p63.txt", "p63\n")
        subprocess.run(["git", "-C", str(seed_dir), "push", "-q", "origin", "factory/remote-pr-62"], check=True)
        subprocess.run(["git", "-C", str(seed_dir), "push", "-q", "origin", "factory/remote-pr-63"], check=True)
        for tid, pr_no in ((62, 602), (63, 603)):
            store.seed_ticket(
                TicketRecord(
                    id=tid,
                    repo_id=1,
                    title=f"PR {tid}",
                    body="",
                    mode="planned",
                    state="awaiting_merge",
                    pr_number=pr_no,
                    branch_name=f"factory/remote-pr-{tid}",
                )
            )
            assert (await lock_mgr.acquire(1, tid, [LockRequest("entity_direct", f"CMP-P{tid}", "modify")])).acquired

        class _CancelSecondPRBroker(_FakeMergeBroker):
            async def merge_pr(
                self,
                pr: PullRequestRef,
                *,
                expected_sha: str,
                method: str = "squash",
                delete_branch: bool = True,
            ) -> str:
                if pr.number == 603:
                    raise asyncio.CancelledError
                return await super().merge_pr(pr, expected_sha=expected_sha, method=method, delete_branch=delete_branch)

        cancel_mid_driver = GitWaveMergeDriver(
            repo_path=worker_checkout,
            base_ref="origin/main",
            state_store=store,
            forge_broker=cast(Any, _CancelSecondPRBroker()),
            repo_owner="mchawa",
            repo_name="demo",
            fetch_remote=True,
        )
        with pytest.raises(asyncio.CancelledError):
            await run_wave_merge_batch(
                store,
                cancel_mid_driver,
                repo_id=1,
                repo_slug="mchawa/demo",
                wave_prefix="eidos/wave",
                ticket_ids=[62, 63],
                check_baseline=True,
            )
        t62 = await store.fetch_ticket(62)
        t63 = await store.fetch_ticket(63)
        assert t62 is not None and t62.state == "merged"
        assert await store.list_ticket_locks(62, active_only=True) == []
        assert t63 is not None and t63.state == "awaiting_merge"

        # 6. Stale half_open in-memory WaveCircuitBreaker (post-cooldown after DB reset) never wedges DB in half_open
        now_t = [100.0]
        half_open_cb = WaveCircuitBreaker(
            window_size=4,
            min_events=2,
            failure_rate_threshold=0.5,
            cooldown_seconds=10.0,
            clock=lambda: now_t[0],
        )
        half_open_cb.record_outcome(False)
        half_open_cb.record_outcome(False)
        assert half_open_cb.state == "open"
        now_t[0] = 120.0
        assert half_open_cb.state == "half_open"

        await store.set_circuit_breaker(state="closed", manual_override=False, failure_rate=0.0, updated_by="ops")
        store.seed_ticket(
            TicketRecord(id=70, repo_id=1, title="AfterHO", body="", mode="direct", state="awaiting_merge")
        )
        activities_ho = FactoryActivities(
            spec_allocator=SpecIdAllocator(store),
            lock_manager=lock_mgr,
            stage_executor=_DummyStageExecutor(),
            state_store=store,
            wave_merge_driver=_StubWaveDriver(culprits=set()),
            wave_circuit_breaker=half_open_cb,
            expected_repo_id=1,
        )
        ho_out = await activities_ho.execute_wave_merge(1, "mchawa/demo", "eidos/wave", [70], True, None)
        assert ho_out.state == "merged"
        cb_ho = await store.get_circuit_breaker()
        assert cb_ho.state == "closed" and cb_ho.failure_rate == 0.0

        # 7. expected_repo_id guard rejects foreign repo wave activities, and run_wave_merge_batch skips foreign tickets
        with pytest.raises(ValueError, match="refusing foreign repo_id=2"):
            await activities_ho.select_wave_candidates(2, 15)
        with pytest.raises(ValueError, match="refusing foreign repo_id=2"):
            await activities_ho.execute_wave_merge(2, "mchawa/other", "eidos/wave", [70], True, None)

        store.seed_ticket(
            TicketRecord(id=80, repo_id=2, title="Foreign", body="", mode="direct", state="awaiting_merge")
        )
        foreign_out = await run_wave_merge_batch(
            store,
            _StubWaveDriver(culprits=set()),
            repo_id=1,
            repo_slug="mchawa/demo",
            wave_prefix="eidos/wave",
            ticket_ids=[80],
            check_baseline=True,
        )
        assert foreign_out.state == "empty"
        t80 = await store.fetch_ticket(80)
        assert t80 is not None and t80.state == "awaiting_merge"

        # 8. Externally merged PR during wave (via webhook) is reconciled as merged and never clobbered to blocked
        store.seed_ticket(
            TicketRecord(id=90, repo_id=1, title="ExtMerged", body="", mode="direct", state="awaiting_merge")
        )

        class _ExternallyMergedDriver:
            async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
                if not ticket_ids:
                    return True
                await store.update_ticket_state(90, "merged")
                return False

        ext_out = await run_wave_merge_batch(
            store,
            _ExternallyMergedDriver(),
            repo_id=1,
            repo_slug="mchawa/demo",
            wave_prefix="eidos/wave",
            ticket_ids=[90],
            check_baseline=True,
        )
        assert ext_out.merged_ticket_ids == (90,)
        assert ext_out.culprit_ticket_ids == ()
        assert ext_out.state == "merged"
        t90 = await store.fetch_ticket(90)
        assert t90 is not None and t90.state == "merged" and t90.missed_conflict is False

    asyncio.run(_run())
