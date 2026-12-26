"""Temporal durable orchestration workflows for Option 1 Single-PR, Archive, and Wave Merge execution."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from worker.workflows.archive import (
    DeltaArchiveInput,
    DeltaArchiveResult,
    DeltaArchiveWorkflow,
)
from worker.workflows.single_pr import (
    BuildVerifyOutcome,
    DraftSpecPlan,
    LockAttemptResult,
    PublishOutcome,
    ReviewOutcome,
    SinglePRTicketWorkflow,
    SpecApprovalSignal,
    TicketWorkflowInput,
    TicketWorkflowResult,
    WorkflowMode,
    WorkflowStatus,
    build_retry_policy,
    provider_task_queue,
)
from worker.workflows.wave_merge import (
    WaveCandidateSelection,
    WaveMergeInput,
    WaveMergeOutcome,
    WaveMergeState,
    WaveMergeWorkflow,
)

if TYPE_CHECKING:
    from worker.activities.worker import (
        FactoryActivities,
        StageExecutor,
        build_workers,
        run_workers,
    )
    from worker.services.artifacts import (
        FilesystemPatchArtifactStore,
        PatchArtifactStore,
        PatchArtifactStoreProtocol,
        PostgresPatchArtifactStore,
        StagedPatchArtifact,
        compute_artifact_digest,
    )
    from worker.services.executor import (
        FactoryStageExecutor,
        HoldoutConfig,
        HttpIndexBlastRadiusClient,
        IndexBlastRadiusProtocol,
        verify_and_fetch_pinned_spec_approval,
        verify_pinned_spec_approval,
    )
    from worker.services.sandboxes import (
        CliEidosVerifier,
        EidosVerifierProtocol,
        KubernetesStageSandboxRunner,
        LocalDockerSandboxRunner,
        SandboxRunnerProtocol,
        StageRunOutput,
    )
    from worker.services.wave_driver import (
        GitWaveMergeDriver,
        run_wave_merge_batch,
        select_disjoint_wave_tickets,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "CliEidosVerifier": ("worker.services.sandboxes", "CliEidosVerifier"),
    "EidosVerifierProtocol": ("worker.services.sandboxes", "EidosVerifierProtocol"),
    "FactoryActivities": ("worker.activities.worker", "FactoryActivities"),
    "FactoryStageExecutor": ("worker.services.executor", "FactoryStageExecutor"),
    "FilesystemPatchArtifactStore": ("worker.services.artifacts", "FilesystemPatchArtifactStore"),
    "GitWaveMergeDriver": ("worker.services.wave_driver", "GitWaveMergeDriver"),
    "HoldoutConfig": ("worker.services.executor", "HoldoutConfig"),
    "HttpIndexBlastRadiusClient": ("worker.services.executor", "HttpIndexBlastRadiusClient"),
    "IndexBlastRadiusProtocol": ("worker.services.executor", "IndexBlastRadiusProtocol"),
    "KubernetesStageSandboxRunner": ("worker.services.sandboxes", "KubernetesStageSandboxRunner"),
    "LocalDockerSandboxRunner": ("worker.services.sandboxes", "LocalDockerSandboxRunner"),
    "PatchArtifactStore": ("worker.services.artifacts", "PatchArtifactStore"),
    "PatchArtifactStoreProtocol": ("worker.services.artifacts", "PatchArtifactStoreProtocol"),
    "PostgresPatchArtifactStore": ("worker.services.artifacts", "PostgresPatchArtifactStore"),
    "SandboxRunnerProtocol": ("worker.services.sandboxes", "SandboxRunnerProtocol"),
    "StageExecutor": ("worker.activities.worker", "StageExecutor"),
    "StageRunOutput": ("worker.services.sandboxes", "StageRunOutput"),
    "StagedPatchArtifact": ("worker.services.artifacts", "StagedPatchArtifact"),
    "build_workers": ("worker.activities.worker", "build_workers"),
    "compute_artifact_digest": ("worker.services.artifacts", "compute_artifact_digest"),
    "run_wave_merge_batch": ("worker.services.wave_driver", "run_wave_merge_batch"),
    "run_workers": ("worker.activities.worker", "run_workers"),
    "select_disjoint_wave_tickets": ("worker.services.wave_driver", "select_disjoint_wave_tickets"),
    "verify_and_fetch_pinned_spec_approval": (
        "worker.services.executor",
        "verify_and_fetch_pinned_spec_approval",
    ),
    "verify_pinned_spec_approval": ("worker.services.executor", "verify_pinned_spec_approval"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value


__all__ = [
    "BuildVerifyOutcome",
    "CliEidosVerifier",
    "DeltaArchiveInput",
    "DeltaArchiveResult",
    "DeltaArchiveWorkflow",
    "DraftSpecPlan",
    "EidosVerifierProtocol",
    "FactoryActivities",
    "FactoryStageExecutor",
    "FilesystemPatchArtifactStore",
    "GitWaveMergeDriver",
    "HoldoutConfig",
    "HttpIndexBlastRadiusClient",
    "IndexBlastRadiusProtocol",
    "KubernetesStageSandboxRunner",
    "LocalDockerSandboxRunner",
    "LockAttemptResult",
    "PatchArtifactStore",
    "PatchArtifactStoreProtocol",
    "PostgresPatchArtifactStore",
    "PublishOutcome",
    "ReviewOutcome",
    "SandboxRunnerProtocol",
    "SinglePRTicketWorkflow",
    "SpecApprovalSignal",
    "StageExecutor",
    "StageRunOutput",
    "StagedPatchArtifact",
    "TicketWorkflowInput",
    "TicketWorkflowResult",
    "WaveCandidateSelection",
    "WaveMergeInput",
    "WaveMergeOutcome",
    "WaveMergeState",
    "WaveMergeWorkflow",
    "WorkflowMode",
    "WorkflowStatus",
    "build_retry_policy",
    "build_workers",
    "compute_artifact_digest",
    "provider_task_queue",
    "run_wave_merge_batch",
    "run_workers",
    "select_disjoint_wave_tickets",
    "verify_and_fetch_pinned_spec_approval",
    "verify_pinned_spec_approval",
]
