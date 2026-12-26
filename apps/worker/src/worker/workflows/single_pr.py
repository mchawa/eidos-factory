"""Temporal durable workflow for Option 1 Single-PR, Direct, and Exploration tracks."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any, cast

from temporalio import workflow
from temporalio.common import RetryPolicy

from factory_core.contracts.workflows import (
    APPROVE_SPEC_SIGNAL_NAME,
    SINGLE_PR_WORKFLOW_NAME,
    BuildVerifyOutcome,
    DraftSpecPlan,
    LockAttemptResult,
    PublishOutcome,
    ResolvedAgentSpec,
    ReviewOutcome,
    SpecApprovalSignal,
    TicketWorkflowInput,
    TicketWorkflowResult,
    TriageOutcome,
    WorkflowMode,
    WorkflowStatus,
    provider_task_queue,
)

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_MAX_REJECTED_APPROVALS = 50


def build_retry_policy(*, max_retries: int = 5, initial_seconds: int = 5, max_seconds: int = 120) -> RetryPolicy:
    """Build a bounded exponential backoff Temporal RetryPolicy matching provider config."""
    if max_retries < 0:
        raise ValueError("max_retries must be >= 0.")
    return RetryPolicy(
        initial_interval=timedelta(seconds=initial_seconds),
        backoff_coefficient=2.0,
        maximum_interval=timedelta(seconds=max_seconds),
        maximum_attempts=max_retries + 1,
    )


@workflow.defn(name=SINGLE_PR_WORKFLOW_NAME)
class SinglePRTicketWorkflow:
    """Durable workflow coordinating Planned (Option 1), Direct, and Exploration tracks."""

    def __init__(self) -> None:
        self._stage: str = "initializing"
        self._expected_contract_hash: str = ""
        self._expected_pr_number: int | None = None
        self._approved: bool = False
        self._approved_by: str | None = None
        self._rejected_approvals: list[str] = []

    def _record_rejection(self, entry: str) -> None:
        if len(self._rejected_approvals) < _MAX_REJECTED_APPROVALS:
            self._rejected_approvals.append(entry)

    @workflow.signal(name=APPROVE_SPEC_SIGNAL_NAME)
    def approve_spec(self, signal: SpecApprovalSignal) -> None:
        """Accept an Option 1 approval only when PR number and contract hash match Stage 1."""
        if self._approved:
            return
        normalized = signal.contract_hash.strip().lower()
        if self._expected_pr_number is not None and signal.pr_number != self._expected_pr_number:
            self._record_rejection(f"pr_mismatch:{signal.pr_number}")
            return
        if not self._expected_contract_hash or normalized != self._expected_contract_hash:
            self._record_rejection(f"hash_mismatch:{signal.approver}")
            return
        self._approved = True
        self._approved_by = signal.approver

    @workflow.query
    def current_stage(self) -> str:
        """Expose the workflow's current lifecycle stage."""
        return self._stage

    @workflow.run
    async def run(self, inp: TicketWorkflowInput) -> TicketWorkflowResult:
        """Execute the ticket workflow while guaranteeing lock cleanup on failures, timeouts, and cancels."""
        retry = build_retry_policy(max_retries=inp.backoff_max_retries)
        stage_timeout = timedelta(seconds=inp.stage_timeout_seconds)
        build_timeout = timedelta(seconds=inp.stage_timeout_seconds + 600)
        heartbeat_timeout = timedelta(seconds=min(60, max(10, inp.stage_timeout_seconds)))
        review_provider = inp.reviewer_provider or inp.provider

        # Optional triage stage: executes only when a matching triage allocation rule or override exists.
        triage_agent = await workflow.execute_activity(
            "resolve_stage_agent",
            args=[
                inp.repo_id,
                inp.mode,
                "triage",
                inp.domain_tag,
                inp.labels,
                inp.agent_overrides,
                inp.provider,
                inp.model,
            ],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=retry,
            result_type=cast(Any, ResolvedAgentSpec | None),
        )
        if triage_agent is not None:
            self._stage = "triaging"
            triage_queue = provider_task_queue(triage_agent.provider_name, base_queue=inp.base_queue)
            await workflow.execute_activity(
                "triage_ticket",
                args=[inp.repo_id, inp.ticket_id, inp.title, inp.body, triage_agent],
                task_queue=triage_queue,
                start_to_close_timeout=stage_timeout,
                heartbeat_timeout=heartbeat_timeout,
                retry_policy=retry,
                result_type=TriageOutcome,
            )

        if inp.mode == "exploration":
            research_agent = await workflow.execute_activity(
                "resolve_stage_agent",
                args=[
                    inp.repo_id,
                    inp.mode,
                    "research",
                    inp.domain_tag,
                    inp.labels,
                    inp.agent_overrides,
                    inp.provider,
                    inp.model,
                ],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=retry,
                result_type=ResolvedAgentSpec,
            )
            research_queue = provider_task_queue(research_agent.provider_name, base_queue=inp.base_queue)
            self._stage = "allocating_exp"
            spec_id = await workflow.execute_activity(
                "allocate_spec_id",
                args=[inp.repo_id, "EXP", inp.year],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=retry,
                result_type=str,
            )
            self._stage = "exploring"
            # INV-SPIKE-ISOLATION: exploration spikes never publish or merge onto the 1-PR code track.
            await workflow.execute_activity(
                "run_exploration_spike",
                args=[
                    inp.repo_id,
                    inp.ticket_id,
                    spec_id,
                    inp.title,
                    inp.body,
                    research_agent.provider_name,
                    research_agent.model,
                    research_agent,
                ],
                task_queue=research_queue,
                start_to_close_timeout=stage_timeout,
                heartbeat_timeout=heartbeat_timeout,
                retry_policy=retry,
            )
            self._stage = "exploration_complete"
            return TicketWorkflowResult(
                ticket_id=inp.ticket_id,
                mode="exploration",
                status="exploration_complete",
                spec_id=spec_id,
            )

        spec_id_opt: str | None = None
        pr_number: int | None = None
        base_head_sha = ""
        branch = f"factory/ticket-{inp.ticket_id}"
        lock_scopes = inp.file_paths
        delta_path = ""

        if inp.mode == "planned":
            plan_agent = await workflow.execute_activity(
                "resolve_stage_agent",
                args=[
                    inp.repo_id,
                    inp.mode,
                    "plan",
                    inp.domain_tag,
                    inp.labels,
                    inp.agent_overrides,
                    inp.provider,
                    inp.model,
                ],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=retry,
                result_type=ResolvedAgentSpec,
            )
            plan_queue = provider_task_queue(plan_agent.provider_name, base_queue=inp.base_queue)
            self._stage = "allocating_dlt"
            spec_id_opt = await workflow.execute_activity(
                "allocate_spec_id",
                args=[inp.repo_id, "DLT", inp.year],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=retry,
                result_type=str,
            )
            self._stage = "planning"
            plan = await workflow.execute_activity(
                "open_draft_spec_pr",
                args=[
                    inp.repo_id,
                    inp.ticket_id,
                    spec_id_opt,
                    inp.title,
                    inp.body,
                    plan_agent.provider_name,
                    plan_agent.model,
                    plan_agent,
                ],
                task_queue=plan_queue,
                start_to_close_timeout=stage_timeout,
                heartbeat_timeout=heartbeat_timeout,
                retry_policy=retry,
                result_type=DraftSpecPlan,
            )
            contract_hash = plan.contract_hash.strip().lower()
            if not _HEX64_RE.match(contract_hash):
                raise ValueError("open_draft_spec_pr returned an invalid SHA-256 contract_hash.")
            pr_number = plan.pr_number
            branch = plan.branch
            base_head_sha = plan.head_sha
            lock_scopes = plan.lock_scopes
            delta_path = plan.delta_path
            self._expected_pr_number = plan.pr_number
            self._expected_contract_hash = contract_hash
            self._stage = "awaiting_spec_approval"
            try:
                await workflow.wait_condition(
                    lambda: self._approved,
                    timeout=timedelta(seconds=inp.approval_timeout_seconds),
                )
            except TimeoutError:
                self._stage = "awaiting_approval_timeout"
                return TicketWorkflowResult(
                    ticket_id=inp.ticket_id,
                    mode="planned",
                    status="awaiting_approval_timeout",
                    spec_id=spec_id_opt,
                    pr_number=pr_number,
                    rejected_approvals=tuple(self._rejected_approvals),
                )

        lock_attempt_started = False
        release_on_exit = True
        locks_acquired = False
        try:
            self._stage = "waiting_lock"
            attempts = max(1, inp.lock_wait_attempts)
            for attempt in range(attempts):
                # Mark started before executing so mid-flight cancels and declared-row timeouts release cleanly.
                lock_attempt_started = True
                lock_res = await workflow.execute_activity(
                    "acquire_locks",
                    args=[inp.repo_id, inp.ticket_id, lock_scopes],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=retry,
                    cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                    result_type=LockAttemptResult,
                )
                if lock_res.acquired:
                    locks_acquired = True
                    break
                if attempt + 1 < attempts:
                    await workflow.sleep(inp.lock_poll_seconds)
            if not locks_acquired:
                self._stage = "lock_timeout"
                return TicketWorkflowResult(
                    ticket_id=inp.ticket_id,
                    mode=inp.mode,
                    status="lock_timeout",
                    spec_id=spec_id_opt,
                    pr_number=pr_number,
                    approved_by=self._approved_by,
                    rejected_approvals=tuple(self._rejected_approvals),
                )

            build_agent = await workflow.execute_activity(
                "resolve_stage_agent",
                args=[
                    inp.repo_id,
                    inp.mode,
                    "build",
                    inp.domain_tag,
                    inp.labels,
                    inp.agent_overrides,
                    inp.provider,
                    inp.model,
                ],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=retry,
                result_type=ResolvedAgentSpec,
            )
            build_queue = provider_task_queue(build_agent.provider_name, base_queue=inp.base_queue)
            self._stage = "building_and_verifying"
            build = await workflow.execute_activity(
                "build_and_verify",
                args=[
                    inp.repo_id,
                    inp.ticket_id,
                    spec_id_opt,
                    pr_number,
                    branch,
                    base_head_sha,
                    self._expected_contract_hash,
                    build_agent.provider_name,
                    build_agent.model,
                    inp.title,
                    inp.body,
                    inp.file_paths,
                    delta_path,
                    build_agent,
                ],
                task_queue=build_queue,
                start_to_close_timeout=build_timeout,
                heartbeat_timeout=heartbeat_timeout,
                retry_policy=retry,
                result_type=BuildVerifyOutcome,
            )
            if not build.ok:
                self._stage = "verification_failed"
                return TicketWorkflowResult(
                    ticket_id=inp.ticket_id,
                    mode=inp.mode,
                    status="verification_failed",
                    spec_id=spec_id_opt,
                    pr_number=pr_number,
                    approved_by=self._approved_by,
                    error=build.error,
                    rejected_approvals=tuple(self._rejected_approvals),
                )

            review_agent = await workflow.execute_activity(
                "resolve_stage_agent",
                args=[
                    inp.repo_id,
                    inp.mode,
                    "review",
                    inp.domain_tag,
                    inp.labels,
                    inp.agent_overrides,
                    review_provider,
                    inp.model,
                    bool(inp.reviewer_provider and inp.reviewer_provider.strip()),
                ],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=retry,
                result_type=ResolvedAgentSpec,
            )
            resolved_review_queue = provider_task_queue(review_agent.provider_name, base_queue=inp.base_queue)
            self._stage = "reviewing"
            review = await workflow.execute_activity(
                "review_changes",
                args=[
                    inp.repo_id,
                    inp.ticket_id,
                    spec_id_opt,
                    pr_number,
                    build.patch_sha256,
                    review_agent.provider_name,
                    review_agent,
                ],
                task_queue=resolved_review_queue,
                start_to_close_timeout=stage_timeout,
                heartbeat_timeout=heartbeat_timeout,
                retry_policy=retry,
                result_type=ReviewOutcome,
            )
            if not review.approved:
                self._stage = "review_rejected"
                return TicketWorkflowResult(
                    ticket_id=inp.ticket_id,
                    mode=inp.mode,
                    status="review_rejected",
                    spec_id=spec_id_opt,
                    pr_number=pr_number,
                    approved_by=self._approved_by,
                    error=review.reason,
                    rejected_approvals=tuple(self._rejected_approvals),
                )

            self._stage = "publishing"
            # Keep held delta_locks once publishing starts so cancellation/completion races never unlock a pushed PR.
            release_on_exit = False
            try:
                pub = await workflow.execute_activity(
                    "publish_and_mark_ready",
                    args=[inp.repo_id, inp.ticket_id, pr_number, branch, base_head_sha, build.patch_sha256, inp.title],
                    start_to_close_timeout=timedelta(seconds=120),
                    retry_policy=retry,
                    cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
                    result_type=PublishOutcome,
                )
            except Exception:
                release_on_exit = True
                raise

            # Push has landed on the remote PR; never release locks if commit status reporting retries or fails.
            self._stage = "reporting_statuses"
            await workflow.execute_activity(
                "publish_commit_statuses",
                args=[inp.repo_id, inp.ticket_id, pub.pr_number, pub.head_sha, inp.mode == "planned"],
                start_to_close_timeout=timedelta(seconds=60),
                retry_policy=retry,
                cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )

            self._stage = "ready_for_merge"
            return TicketWorkflowResult(
                ticket_id=inp.ticket_id,
                mode=inp.mode,
                status="ready_for_merge",
                spec_id=spec_id_opt,
                pr_number=pub.pr_number,
                head_sha=pub.head_sha,
                approved_by=self._approved_by,
                rejected_approvals=tuple(self._rejected_approvals),
            )
        finally:
            if lock_attempt_started and release_on_exit:
                await workflow.execute_activity(
                    "release_locks",
                    args=[inp.repo_id, inp.ticket_id],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=retry,
                    result_type=int,
                )


__all__ = [
    "BuildVerifyOutcome",
    "DraftSpecPlan",
    "LockAttemptResult",
    "PublishOutcome",
    "ReviewOutcome",
    "SinglePRTicketWorkflow",
    "SpecApprovalSignal",
    "TicketWorkflowInput",
    "TicketWorkflowResult",
    "WorkflowMode",
    "WorkflowStatus",
    "build_retry_policy",
    "provider_task_queue",
]
