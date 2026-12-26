"""Temporal workflow for periodic eidos delta archive maintenance."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

from factory_core.contracts.workflows import (
    DELTA_ARCHIVE_WORKFLOW_NAME,
    DeltaArchiveInput,
    DeltaArchiveResult,
)


@workflow.defn(name=DELTA_ARCHIVE_WORKFLOW_NAME)
class DeltaArchiveWorkflow:
    """Invokes eidos delta archive maintenance on a schedule to keep eidos/deltas/ lean."""

    @workflow.run
    async def run(self, inp: DeltaArchiveInput) -> DeltaArchiveResult:
        """Archive terminal deltas older than keep_recent."""
        if inp.keep_recent < 1:
            raise ValueError("keep_recent must be >= 1.")
        return await workflow.execute_activity(
            "run_delta_archive",
            args=[inp.repo_id, inp.repo_slug, inp.keep_recent],
            start_to_close_timeout=timedelta(seconds=300),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=10),
                backoff_coefficient=2.0,
                maximum_attempts=3,
            ),
            result_type=DeltaArchiveResult,
        )


__all__ = ["DeltaArchiveInput", "DeltaArchiveResult", "DeltaArchiveWorkflow"]
