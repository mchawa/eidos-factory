"""Temporal sandbox-safe workflow for batched disjoint wave merging and binary bisection."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

from factory_core.contracts.workflows import (
    WAVE_MERGE_WORKFLOW_NAME,
    WaveCandidateSelection,
    WaveMergeInput,
    WaveMergeOutcome,
    WaveMergeState,
)


@workflow.defn(name=WAVE_MERGE_WORKFLOW_NAME)
class WaveMergeWorkflow:
    """Selects mutually disjoint ready PRs and merges them via WaveBisectCoordinator."""

    @workflow.run
    async def run(self, inp: WaveMergeInput) -> WaveMergeOutcome:
        """Select disjoint ready tickets and execute a single-repo wave-bisect merge."""
        if inp.max_batch_size < 1:
            raise ValueError("max_batch_size must be >= 1.")
        retry = RetryPolicy(
            initial_interval=timedelta(seconds=5),
            backoff_coefficient=2.0,
            maximum_interval=timedelta(seconds=60),
            maximum_attempts=3,
        )
        selection = await workflow.execute_activity(
            "select_wave_candidates",
            args=[inp.repo_id, inp.max_batch_size],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=retry,
            result_type=WaveCandidateSelection,
        )
        if not selection.allowed:
            return WaveMergeOutcome(
                batch_id=None,
                selected_ticket_ids=(),
                merged_ticket_ids=(),
                culprit_ticket_ids=(),
                wave_calls=0,
                state="breaker_open",
                error=selection.reason or "Wave circuit breaker is open.",
            )
        if not selection.ticket_ids:
            return WaveMergeOutcome(
                batch_id=None,
                selected_ticket_ids=(),
                merged_ticket_ids=(),
                culprit_ticket_ids=(),
                wave_calls=0,
                state="empty",
            )
        return await workflow.execute_activity(
            "execute_wave_merge",
            args=[
                inp.repo_id,
                inp.repo_slug,
                inp.wave_prefix,
                list(selection.ticket_ids),
                inp.check_baseline,
                inp.max_wave_calls,
            ],
            start_to_close_timeout=timedelta(seconds=1800),
            heartbeat_timeout=timedelta(seconds=60),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=10),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=120),
                maximum_attempts=2,
            ),
            result_type=WaveMergeOutcome,
        )


__all__ = [
    "WaveCandidateSelection",
    "WaveMergeInput",
    "WaveMergeOutcome",
    "WaveMergeState",
    "WaveMergeWorkflow",
]
