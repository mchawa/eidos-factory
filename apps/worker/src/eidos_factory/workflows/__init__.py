"""Temporal durable orchestration workflows for Option 1 Single-PR, Archive, and Wave Merge execution."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from eidos_factory.workflows.archive import (
    DeltaArchiveInput,
    DeltaArchiveResult,
    DeltaArchiveWorkflow,
)
from eidos_factory.workflows.single_pr import (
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
from eidos_factory.workflows.wave_merge import (
    WaveCandidateSelection,
    WaveMergeInput,
    WaveMergeOutcome,
    WaveMergeState,
    WaveMergeWorkflow,
)

if TYPE_CHECKING:
    from eidos_factory.workflows.artifacts import (
        FilesystemPatchArtifactStore,
        PatchArtifactStore,
        PatchArtifactStoreProtocol,
        PostgresPatchArtifactStore,
        StagedPatchArtifact,
        compute_artifact_digest,
    )
    from eidos_factory.workflows.executor import (
        FactoryStageExecutor,
        HoldoutConfig,
        IndexBlastRadiusProtocol,
        verify_and_fetch_pinned_spec_approval,
        verify_pinned_spec_approval,
    )
    from eidos_factory.workflows.sandboxes import (
        CliEidosVerifier,
        EidosVerifierProtocol,
        KubernetesStageSandboxRunner,
        LocalDockerSandboxRunner,
        SandboxRunnerProtocol,
        StageRunOutput,
    )
    from eidos_factory.workflows.wave_driver import (
        GitWaveMergeDriver,
        run_wave_merge_batch,
        select_disjoint_wave_tickets,
    )
    from eidos_factory.workflows.worker import (
        FactoryActivities,
        StageExecutor,
        build_workers,
        run_workers,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "CliEidosVerifier": ("eidos_factory.workflows.sandboxes", "CliEidosVerifier"),
    "EidosVerifierProtocol": ("eidos_factory.workflows.sandboxes", "EidosVerifierProtocol"),
    "FactoryActivities": ("eidos_factory.workflows.worker", "FactoryActivities"),
    "FactoryStageExecutor": ("eidos_factory.workflows.executor", "FactoryStageExecutor"),
    "FilesystemPatchArtifactStore": ("eidos_factory.workflows.artifacts", "FilesystemPatchArtifactStore"),
    "GitWaveMergeDriver": ("eidos_factory.workflows.wave_driver", "GitWaveMergeDriver"),
    "HoldoutConfig": ("eidos_factory.workflows.executor", "HoldoutConfig"),
    "IndexBlastRadiusProtocol": ("eidos_factory.workflows.executor", "IndexBlastRadiusProtocol"),
    "KubernetesStageSandboxRunner": ("eidos_factory.workflows.sandboxes", "KubernetesStageSandboxRunner"),
    "LocalDockerSandboxRunner": ("eidos_factory.workflows.sandboxes", "LocalDockerSandboxRunner"),
    "PatchArtifactStore": ("eidos_factory.workflows.artifacts", "PatchArtifactStore"),
    "PatchArtifactStoreProtocol": ("eidos_factory.workflows.artifacts", "PatchArtifactStoreProtocol"),
    "PostgresPatchArtifactStore": ("eidos_factory.workflows.artifacts", "PostgresPatchArtifactStore"),
    "SandboxRunnerProtocol": ("eidos_factory.workflows.sandboxes", "SandboxRunnerProtocol"),
    "StageExecutor": ("eidos_factory.workflows.worker", "StageExecutor"),
    "StageRunOutput": ("eidos_factory.workflows.sandboxes", "StageRunOutput"),
    "StagedPatchArtifact": ("eidos_factory.workflows.artifacts", "StagedPatchArtifact"),
    "build_workers": ("eidos_factory.workflows.worker", "build_workers"),
    "compute_artifact_digest": ("eidos_factory.workflows.artifacts", "compute_artifact_digest"),
    "run_wave_merge_batch": ("eidos_factory.workflows.wave_driver", "run_wave_merge_batch"),
    "run_workers": ("eidos_factory.workflows.worker", "run_workers"),
    "select_disjoint_wave_tickets": ("eidos_factory.workflows.wave_driver", "select_disjoint_wave_tickets"),
    "verify_and_fetch_pinned_spec_approval": (
        "eidos_factory.workflows.executor",
        "verify_and_fetch_pinned_spec_approval",
    ),
    "verify_pinned_spec_approval": ("eidos_factory.workflows.executor", "verify_pinned_spec_approval"),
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
