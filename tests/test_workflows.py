"""Tests for Temporal SinglePRTicketWorkflow and DeltaArchiveWorkflow orchestration."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from temporalio.converter import DataConverter

from eidos_factory.workflows import (
    BuildVerifyOutcome,
    DeltaArchiveInput,
    DeltaArchiveResult,
    DeltaArchiveWorkflow,
    DraftSpecPlan,
    LockAttemptResult,
    PublishOutcome,
    ReviewOutcome,
    SinglePRTicketWorkflow,
    SpecApprovalSignal,
    TicketWorkflowInput,
    build_retry_policy,
    provider_task_queue,
)


def _roundtrip(value: Any, result_type: Any) -> Any:
    """Force payloads through Temporal's default JSON converter to catch missing result_type=."""
    converter = DataConverter.default.payload_converter
    payloads = converter.to_payloads([value])
    decoded = converter.from_payloads(payloads, type_hints=[result_type] if result_type is not None else None)
    return decoded[0]


def _base_input(**overrides: Any) -> TicketWorkflowInput:
    kwargs: dict[str, Any] = {
        "repo_id": 1,
        "ticket_id": 50,
        "mode": "planned",
        "title": "Add billing guard",
        "provider": "anthropic",
        "model": "claude-sonnet-4-6",
        "lock_wait_attempts": 3,
        "lock_poll_seconds": 5,
    }
    kwargs.update(overrides)
    return TicketWorkflowInput(**kwargs)


def test_task_queue_and_retry_policy() -> None:
    """Validate per-provider queue naming and exponential backoff policy helpers."""
    assert provider_task_queue("Anthropic / Prod") == "eidos-factory-provider-anthropic-prod"
    policy = build_retry_policy(max_retries=4)
    assert policy.maximum_attempts == 5
    with pytest.raises(ValueError):
        provider_task_queue("!!!")
    with pytest.raises(ValueError):
        build_retry_policy(max_retries=-1)


def test_planned_single_pr_workflow_and_lock_release_invariant(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-WORKFLOW-RELEASES-LOCKS across payload round-trips, timeouts, cancels, direct, and exploration."""
    from eidos_factory.workflows import archive as archive_mod
    from eidos_factory.workflows import single_pr as mod

    def _run_scenario(
        inp: TicketWorkflowInput,
        *,
        signals: tuple[SpecApprovalSignal, ...] | list[SpecApprovalSignal] = (),
        lock_sequence: list[LockAttemptResult] | None = None,
        build_result: BuildVerifyOutcome | Exception = BuildVerifyOutcome(ok=True, patch_sha256="abc"),
        review_result: ReviewOutcome = ReviewOutcome(approved=True),
        draft_hash: str = "aa" * 32,
        timeout_wait: bool = False,
        cancel_on_acquire: bool = False,
    ) -> tuple[Any, list[str], list[float]]:
        calls: list[str] = []
        sleeps: list[float] = []
        locks_iter = iter(lock_sequence or [LockAttemptResult(acquired=True)])
        wf = SinglePRTicketWorkflow()

        async def _fake_exec(name: str, *, args: list[Any], result_type: Any = None, **kwargs: Any) -> Any:
            calls.append(name)
            if name == "allocate_spec_id":
                return _roundtrip(f"{args[1]}-2026-001", result_type)
            if name == "open_draft_spec_pr":
                return _roundtrip(
                    DraftSpecPlan(
                        pr_number=10,
                        branch="factory/t50",
                        head_sha="head1",
                        contract_hash=draft_hash,
                        lock_scopes=("CMP-A",),
                    ),
                    result_type,
                )
            if name == "acquire_locks":
                assert (
                    kwargs.get("cancellation_type") == mod.workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED
                )
                if cancel_on_acquire:
                    raise asyncio.CancelledError()
                return _roundtrip(next(locks_iter), result_type)
            if name == "build_and_verify":
                if isinstance(build_result, Exception):
                    raise build_result
                return _roundtrip(build_result, result_type)
            if name == "review_changes":
                return _roundtrip(review_result, result_type)
            if name == "publish_and_mark_ready":
                assert (
                    kwargs.get("cancellation_type") == mod.workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED
                )
                return _roundtrip(PublishOutcome(pr_number=10, head_sha="head2"), result_type)
            if name == "release_locks":
                assert result_type is int
                return _roundtrip(1, result_type)
            if name == "run_exploration_spike":
                return None
            raise AssertionError(f"Unexpected activity: {name}")

        async def _fake_wait(cond: Any, timeout: Any) -> None:
            for sig in signals:
                wf.approve_spec(sig)
            if timeout_wait or not cond():
                raise TimeoutError("approval timed out")

        async def _fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        monkeypatch.setattr(mod.workflow, "execute_activity", _fake_exec)
        monkeypatch.setattr(mod.workflow, "wait_condition", _fake_wait)
        monkeypatch.setattr(mod.workflow, "sleep", _fake_sleep)
        result = asyncio.run(wf.run(inp))
        assert wf.current_stage() == result.status
        return result, calls, sleeps

    # 1. Planned mode validates round-tripped results, rejects tampered/mismatched signals, ignores late signals,
    #    and retains held locks while PR awaits merge.
    res_ok, calls_ok, sleeps_ok = _run_scenario(
        _base_input(),
        signals=[
            SpecApprovalSignal(approver="eve", contract_hash="bb" * 32, pr_number=10),
            SpecApprovalSignal(approver="alice", contract_hash="aa" * 32, pr_number=99),
            SpecApprovalSignal(approver="alice", contract_hash="AA" * 32, pr_number=10),
            SpecApprovalSignal(approver="late", contract_hash="cc" * 32, pr_number=10),
        ],
        lock_sequence=[
            LockAttemptResult(acquired=False, conflicting_ticket_ids=(2,)),
            LockAttemptResult(acquired=True),
        ],
    )
    assert res_ok.status == "ready_for_merge"
    assert res_ok.approved_by == "alice"
    assert res_ok.rejected_approvals == ("hash_mismatch:eve", "pr_mismatch:99")
    assert sleeps_ok == [5]
    assert "release_locks" not in calls_ok

    # 2. Invalid contract_hash returned by planning activity fails closed.
    with pytest.raises(ValueError, match="SHA-256"):
        _run_scenario(_base_input(), draft_hash="not-a-hash")

    # 3. Approval timeout never acquires locks.
    res_timeout, calls_timeout, _ = _run_scenario(_base_input(), timeout_wait=True)
    assert res_timeout.status == "awaiting_approval_timeout"
    assert "acquire_locks" not in calls_timeout

    # 4. Lock exhaustion releases declared rows.
    res_lock, calls_lock, sleeps_lock = _run_scenario(
        _base_input(lock_wait_attempts=2),
        signals=[SpecApprovalSignal(approver="alice", contract_hash="aa" * 32, pr_number=10)],
        lock_sequence=[LockAttemptResult(acquired=False), LockAttemptResult(acquired=False)],
    )
    assert res_lock.status == "lock_timeout"
    assert sleeps_lock == [5]
    assert calls_lock[-1] == "release_locks"

    # 5. Mid-flight cancel inside acquire_locks and build exception both trigger release_locks.
    observed_calls: list[str] = []

    def _run_expect_exc(exc_type: type[BaseException], match: str | None = None, **run_kwargs: Any) -> None:
        wf_exc = SinglePRTicketWorkflow()
        observed_calls.clear()

        async def _exc_exec(name: str, *, args: list[Any], result_type: Any = None, **kwargs: Any) -> Any:
            observed_calls.append(name)
            if name == "acquire_locks":
                if run_kwargs.get("cancel_on_acquire"):
                    raise asyncio.CancelledError()
                return _roundtrip(LockAttemptResult(acquired=True), result_type)
            if name == "build_and_verify":
                raise RuntimeError("sandbox crashed")
            if name == "release_locks":
                return None
            raise AssertionError(f"Unexpected activity: {name}")

        monkeypatch.setattr(mod.workflow, "execute_activity", _exc_exec)
        with pytest.raises(exc_type, match=match):
            asyncio.run(wf_exc.run(_base_input(mode="direct", file_paths=("src/a.py",))))
        assert observed_calls[-1] == "release_locks"

    _run_expect_exc(asyncio.CancelledError, cancel_on_acquire=True)
    _run_expect_exc(RuntimeError, match="sandbox crashed")
    # Restore standard scenario runner by re-invoking monkeypatch via _run_scenario (which re-sets execute_activity).

    # 6. Build failure and review rejection both release locks.
    res_build, calls_build, _ = _run_scenario(
        _base_input(),
        signals=[SpecApprovalSignal(approver="alice", contract_hash="aa" * 32, pr_number=10)],
        build_result=BuildVerifyOutcome(ok=False, error="drift failed"),
    )
    assert res_build.status == "verification_failed"
    assert calls_build[-1] == "release_locks"

    res_rev, calls_rev, _ = _run_scenario(
        _base_input(),
        signals=[SpecApprovalSignal(approver="alice", contract_hash="aa" * 32, pr_number=10)],
        review_result=ReviewOutcome(approved=False, reason="missing test"),
    )
    assert res_rev.status == "review_rejected"
    assert calls_rev[-1] == "release_locks"

    # 7. Direct mode skips Draft Spec PR and retains held locks while awaiting merge.
    res_direct, calls_direct, _ = _run_scenario(_base_input(mode="direct", file_paths=("src/a.py",)))
    assert res_direct.status == "ready_for_merge"
    assert "open_draft_spec_pr" not in calls_direct
    assert "release_locks" not in calls_direct

    # 8. Exploration mode stays isolated (never publishes or merges).
    res_exp, calls_exp, _ = _run_scenario(_base_input(mode="exploration"))
    assert res_exp.status == "exploration_complete"
    assert res_exp.spec_id == "EXP-2026-001"
    assert calls_exp == ["allocate_spec_id", "run_exploration_spike"]

    # 9. DeltaArchiveWorkflow round-trips DeltaArchiveResult cleanly via result_type.
    async def _fake_archive(name: str, *, args: list[Any], result_type: Any = None, **kwargs: Any) -> Any:
        assert name == "run_delta_archive"
        assert args == [1, "mchawa/demo", 15]
        return _roundtrip(DeltaArchiveResult(archived_count=3, pr_number=88), result_type)

    monkeypatch.setattr(archive_mod.workflow, "execute_activity", _fake_archive)
    arch_res = asyncio.run(DeltaArchiveWorkflow().run(DeltaArchiveInput(repo_id=1, repo_slug="mchawa/demo")))
    assert arch_res == DeltaArchiveResult(archived_count=3, pr_number=88)
    with pytest.raises(ValueError, match="keep_recent"):
        asyncio.run(DeltaArchiveWorkflow().run(DeltaArchiveInput(repo_id=1, repo_slug="mchawa/demo", keep_recent=0)))
