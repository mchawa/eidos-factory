"""Temporal durable workflow for Option 1 Single-PR, Direct, and Exploration tracks."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal

from temporalio import workflow
from temporalio.common import RetryPolicy

WorkflowMode = Literal["planned", "direct", "exploration"]
WorkflowStatus = Literal[
    "ready_for_merge",
    "exploration_complete",
    "awaiting_approval_timeout",
    "lock_timeout",
    "verification_failed",
    "review_rejected",
]

_QUEUE_TOKEN_RE = re.compile(r"[^a-z0-9-]+")
_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_MAX_REJECTED_APPROVALS = 50


def provider_task_queue(provider: str, *, base_queue: str = "eidos-factory") -> str:
    """Return a sanitized per-provider Temporal task queue name for semaphore throttling."""
    slug = _QUEUE_TOKEN_RE.sub("-", provider.strip().lower()).strip("-")
    if not slug:
        raise ValueError("Provider name must contain alphanumeric characters.")
    return f"{base_queue.strip('-')}-provider-{slug}"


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


@dataclass(frozen=True, slots=True)
class TicketWorkflowInput:
    """Immutable workflow input for a single ticket lifecycle."""

    repo_id: int
    ticket_id: int
    mode: WorkflowMode
    title: str
    provider: str
    model: str
    base_queue: str = "eidos-factory"
    approval_timeout_seconds: int = 7 * 24 * 3600
    lock_wait_attempts: int = 60
    lock_poll_seconds: int = 30
    stage_timeout_seconds: int = 1800
    backoff_max_retries: int = 5
    file_paths: tuple[str, ...] = ()
    year: int | None = None
    body: str = ""
    priority: int = 100
    reviewer_provider: str | None = None


@dataclass(frozen=True, slots=True)
class SpecApprovalSignal:
    """Verified Option 1 approval signal delivered by the Forge Broker webhook handler."""

    approver: str
    contract_hash: str
    pr_number: int


@dataclass(frozen=True, slots=True)
class DraftSpecPlan:
    """Stage 1 Draft PR planning outcome."""

    pr_number: int
    branch: str
    head_sha: str
    contract_hash: str
    lock_scopes: tuple[str, ...] = ()
    delta_path: str = ""


@dataclass(frozen=True, slots=True)
class LockAttemptResult:
    """Outcome of one atomic lock acquisition attempt."""

    acquired: bool
    conflicting_ticket_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class BuildVerifyOutcome:
    """Outcome of sandboxed build plus deterministic Gatekeeper verification."""

    ok: bool
    patch_sha256: str = ""
    error: str = ""


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    """Outcome of independent adversarial review."""

    approved: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PublishOutcome:
    """Outcome of pushing verified commits and marking the PR/MR ready for review."""

    pr_number: int
    head_sha: str


@dataclass(frozen=True, slots=True)
class TicketWorkflowResult:
    """Final durable state returned by SinglePRTicketWorkflow."""

    ticket_id: int
    mode: WorkflowMode
    status: WorkflowStatus
    spec_id: str | None = None
    pr_number: int | None = None
    head_sha: str | None = None
    approved_by: str | None = None
    error: str = ""
    rejected_approvals: tuple[str, ...] = field(default_factory=tuple)


@workflow.defn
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

    @workflow.signal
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
        worker_queue = provider_task_queue(inp.provider, base_queue=inp.base_queue)
        review_provider = inp.reviewer_provider or inp.provider
        review_queue = provider_task_queue(review_provider, base_queue=inp.base_queue)

        if inp.mode == "exploration":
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
                args=[inp.repo_id, inp.ticket_id, spec_id, inp.title, inp.body, inp.provider, inp.model],
                task_queue=worker_queue,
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
                args=[inp.repo_id, inp.ticket_id, spec_id_opt, inp.title, inp.body, inp.provider, inp.model],
                task_queue=worker_queue,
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
                    inp.provider,
                    inp.model,
                    inp.title,
                    inp.body,
                    inp.file_paths,
                    delta_path,
                ],
                task_queue=worker_queue,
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

            self._stage = "reviewing"
            review = await workflow.execute_activity(
                "review_changes",
                args=[inp.repo_id, inp.ticket_id, spec_id_opt, pr_number, build.patch_sha256, review_provider],
                task_queue=review_queue,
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
