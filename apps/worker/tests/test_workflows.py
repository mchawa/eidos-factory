"""Tests for Temporal SinglePRTicketWorkflow and DeltaArchiveWorkflow orchestration."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from temporalio.converter import DataConverter

from worker import (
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


def test_workflows_prepare_inside_temporal_sandbox() -> None:
    """Verify Temporal's real SandboxedWorkflowRunner loads SinglePRTicketWorkflow and DeltaArchiveWorkflow cleanly."""
    from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner

    async def _check() -> None:
        runner = SandboxedWorkflowRunner()
        for wf_cls in (SinglePRTicketWorkflow, DeltaArchiveWorkflow):
            defn: Any = getattr(wf_cls, "__temporal_workflow_definition")
            runner.prepare_workflow(defn)

    asyncio.run(_check())


def test_planned_single_pr_workflow_and_lock_release_invariant(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-WORKFLOW-RELEASES-LOCKS across payload round-trips, timeouts, cancels, direct, and exploration."""
    from datetime import timedelta
    from typing import cast

    from factory_core.contracts.workflows import ResolvedAgentSpec
    from worker.workflows import archive as archive_mod
    from worker.workflows import single_pr as mod

    def _stub_agent(stage: str, provider: str, model: str) -> ResolvedAgentSpec | None:
        if stage == "triage":
            return None
        return ResolvedAgentSpec(
            stage=cast(Any, stage),
            agent_profile_id=1,
            agent_slug=f"{stage}-agent",
            agent_version=1,
            role="reviewer" if stage == "review" else ("planner" if stage == "plan" else "builder"),
            harness_name="goose",
            provider_name=provider,
            provider_api_key_env=f"{provider.upper()}_API_KEY",
            provider_max_concurrent_runs=2,
            model=model,
            max_concurrent_runs=2,
            prompt_body="Test prompt",
        )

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
        fail_commit_status: bool = False,
    ) -> tuple[Any, list[str], list[float], dict[str, dict[str, Any]]]:
        calls: list[str] = []
        sleeps: list[float] = []
        call_meta: dict[str, dict[str, Any]] = {}
        locks_iter = iter(lock_sequence or [LockAttemptResult(acquired=True)])
        wf = SinglePRTicketWorkflow()

        async def _fake_exec(name: str, *, args: list[Any], result_type: Any = None, **kwargs: Any) -> Any:
            calls.append(name)
            call_meta[name] = {"args": list(args), **kwargs}
            if name == "resolve_stage_agent":
                return _roundtrip(_stub_agent(args[2], args[6], args[7]), result_type)
            if name == "allocate_spec_id":
                return _roundtrip(f"{args[1]}-2026-001", result_type)
            if name == "open_draft_spec_pr":
                assert kwargs.get("heartbeat_timeout") is not None
                return _roundtrip(
                    DraftSpecPlan(
                        pr_number=10,
                        branch="factory/t50",
                        head_sha="head1",
                        contract_hash=draft_hash,
                        lock_scopes=("CMP-A",),
                        delta_path="eidos/deltas/dlt-2026-001-demo.md",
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
                assert kwargs.get("heartbeat_timeout") is not None
                assert kwargs.get("start_to_close_timeout") == timedelta(seconds=inp.stage_timeout_seconds + 600)
                if isinstance(build_result, Exception):
                    raise build_result
                return _roundtrip(build_result, result_type)
            if name == "review_changes":
                assert kwargs.get("heartbeat_timeout") is not None
                return _roundtrip(review_result, result_type)
            if name == "publish_and_mark_ready":
                assert (
                    kwargs.get("cancellation_type") == mod.workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED
                )
                return _roundtrip(PublishOutcome(pr_number=10, head_sha="head2"), result_type)
            if name == "publish_commit_statuses":
                if fail_commit_status:
                    raise RuntimeError("transient 502 status failure")
                return None
            if name == "release_locks":
                assert result_type is int
                return _roundtrip(1, result_type)
            if name == "run_exploration_spike":
                assert kwargs.get("heartbeat_timeout") is not None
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
        return result, calls, sleeps, call_meta

    # 1. Planned mode validates round-tripped results, propagates body/provider/delta_path, routes review_changes
    #    to reviewer_provider queue, runs publish_commit_statuses separately, and retains held locks.
    res_ok, calls_ok, sleeps_ok, meta_ok = _run_scenario(
        _base_input(body="Full ticket context", reviewer_provider="openai"),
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
    assert "publish_commit_statuses" in calls_ok
    assert "release_locks" not in calls_ok
    assert meta_ok["open_draft_spec_pr"]["args"][4:6] == ["Full ticket context", "anthropic"]
    assert meta_ok["build_and_verify"]["args"][7] == "anthropic"
    assert meta_ok["build_and_verify"]["args"][10] == "Full ticket context"
    assert meta_ok["build_and_verify"]["args"][12] == "eidos/deltas/dlt-2026-001-demo.md"
    assert meta_ok["review_changes"]["task_queue"] == provider_task_queue("openai")
    assert meta_ok["review_changes"]["args"][5] == "openai"

    # 1b. Transient failure in publish_commit_statuses after push succeeds MUST NOT release held locks (H6).
    with pytest.raises(RuntimeError, match="transient 502"):
        wf_status_fail = SinglePRTicketWorkflow()
        seen_after_push: list[str] = []

        async def _status_fail_exec(name: str, *, args: list[Any], result_type: Any = None, **kwargs: Any) -> Any:
            seen_after_push.append(name)
            if name == "resolve_stage_agent":
                return _roundtrip(_stub_agent(args[2], args[6], args[7]), result_type)
            if name == "acquire_locks":
                return _roundtrip(LockAttemptResult(acquired=True), result_type)
            if name == "build_and_verify":
                return _roundtrip(BuildVerifyOutcome(ok=True, patch_sha256="abc"), result_type)
            if name == "review_changes":
                return _roundtrip(ReviewOutcome(approved=True), result_type)
            if name == "publish_and_mark_ready":
                return _roundtrip(PublishOutcome(pr_number=10, head_sha="head2"), result_type)
            if name == "publish_commit_statuses":
                raise RuntimeError("transient 502")
            raise AssertionError(f"Unexpected activity after push: {name}")

        monkeypatch.setattr(mod.workflow, "execute_activity", _status_fail_exec)
        asyncio.run(wf_status_fail.run(_base_input(mode="direct", file_paths=("src/a.py",))))
    assert "release_locks" not in seen_after_push

    # 2. Invalid contract_hash returned by planning activity fails closed.
    with pytest.raises(ValueError, match="SHA-256"):
        _run_scenario(_base_input(), draft_hash="not-a-hash")

    # 3. Approval timeout never acquires locks.
    res_timeout, calls_timeout, _, _ = _run_scenario(_base_input(), timeout_wait=True)
    assert res_timeout.status == "awaiting_approval_timeout"
    assert "acquire_locks" not in calls_timeout

    # 4. Lock exhaustion releases declared rows.
    res_lock, calls_lock, sleeps_lock, _ = _run_scenario(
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
            if name == "resolve_stage_agent":
                return _roundtrip(_stub_agent(args[2], args[6], args[7]), result_type)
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

    # 6. Build failure and review rejection both release locks.
    res_build, calls_build, _, _ = _run_scenario(
        _base_input(),
        signals=[SpecApprovalSignal(approver="alice", contract_hash="aa" * 32, pr_number=10)],
        build_result=BuildVerifyOutcome(ok=False, error="drift failed"),
    )
    assert res_build.status == "verification_failed"
    assert calls_build[-1] == "release_locks"

    res_rev, calls_rev, _, _ = _run_scenario(
        _base_input(),
        signals=[SpecApprovalSignal(approver="alice", contract_hash="aa" * 32, pr_number=10)],
        review_result=ReviewOutcome(approved=False, reason="missing test"),
    )
    assert res_rev.status == "review_rejected"
    assert calls_rev[-1] == "release_locks"

    # 7. Direct mode skips Draft Spec PR, reports statuses, and retains held locks while awaiting merge.
    res_direct, calls_direct, _, _ = _run_scenario(_base_input(mode="direct", file_paths=("src/a.py",)))
    assert res_direct.status == "ready_for_merge"
    assert "open_draft_spec_pr" not in calls_direct
    assert "publish_commit_statuses" in calls_direct
    assert "release_locks" not in calls_direct

    # 8. Exploration mode stays isolated (never publishes or merges) and receives title + body + provider.
    res_exp, calls_exp, _, meta_exp = _run_scenario(_base_input(mode="exploration", body="Spike details"))
    assert res_exp.status == "exploration_complete"
    assert res_exp.spec_id == "EXP-2026-001"
    assert calls_exp == [
        "resolve_stage_agent",
        "resolve_stage_agent",
        "allocate_spec_id",
        "run_exploration_spike",
    ]
    assert meta_exp["run_exploration_spike"]["args"][3:6] == ["Add billing guard", "Spike details", "anthropic"]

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

    # 10. Registered workflow/signal names and DTOs match factory_core.contracts.workflows wire contracts.
    from temporalio.workflow import _Definition

    from factory_core.contracts.workflows import (
        APPROVE_SPEC_SIGNAL_NAME,
        DELTA_ARCHIVE_WORKFLOW_NAME,
        SINGLE_PR_WORKFLOW_NAME,
        WAVE_MERGE_WORKFLOW_NAME,
    )
    from factory_core.contracts.workflows import (
        SpecApprovalSignal as ContractSpecApprovalSignal,
    )
    from factory_core.contracts.workflows import (
        TicketWorkflowInput as ContractTicketWorkflowInput,
    )
    from worker.workflows.wave_merge import WaveMergeWorkflow

    assert _Definition.must_from_class(SinglePRTicketWorkflow).name == SINGLE_PR_WORKFLOW_NAME
    assert _Definition.must_from_class(DeltaArchiveWorkflow).name == DELTA_ARCHIVE_WORKFLOW_NAME
    assert _Definition.must_from_class(WaveMergeWorkflow).name == WAVE_MERGE_WORKFLOW_NAME
    assert APPROVE_SPEC_SIGNAL_NAME in _Definition.must_from_class(SinglePRTicketWorkflow).signals
    assert ContractTicketWorkflowInput is TicketWorkflowInput
    assert ContractSpecApprovalSignal is SpecApprovalSignal
    sample_input = ContractTicketWorkflowInput(
        repo_id=1, ticket_id=9, mode="planned", title="Contract", provider="anthropic", model="m"
    )
    assert _roundtrip(sample_input, TicketWorkflowInput) == sample_input
    sample_sig = ContractSpecApprovalSignal(approver="alice", contract_hash="ab" * 32, pr_number=7)
    assert _roundtrip(sample_sig, SpecApprovalSignal) == sample_sig
