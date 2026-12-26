"""Temporal sandbox-safe workflow for batched disjoint wave merging and binary bisection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from temporalio import workflow
from temporalio.common import RetryPolicy

WaveMergeState = Literal["merged", "partial", "empty", "aborted", "breaker_open"]


@dataclass(frozen=True, slots=True)
class WaveMergeInput:
    """Parameters for selecting and merging one disjoint wave batch."""

    repo_id: int
    repo_slug: str
    wave_prefix: str = "eidos/wave"
    max_batch_size: int = 15
    check_baseline: bool = True
    max_wave_calls: int | None = None


@dataclass(frozen=True, slots=True)
class WaveCandidateSelection:
    """Outcome of selecting mutually disjoint awaiting_merge ticket candidates."""

    allowed: bool
    ticket_ids: tuple[int, ...] = ()
    reason: str = ""


@dataclass(frozen=True, slots=True)
class WaveMergeOutcome:
    """Durable outcome of a WaveMergeWorkflow execution."""

    batch_id: int | None
    selected_ticket_ids: tuple[int, ...]
    merged_ticket_ids: tuple[int, ...]
    culprit_ticket_ids: tuple[int, ...]
    wave_calls: int
    state: WaveMergeState
    error: str = ""


@workflow.defn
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
