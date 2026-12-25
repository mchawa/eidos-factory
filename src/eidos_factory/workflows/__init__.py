"""Temporal durable orchestration workflows for Option 1 Single-PR execution."""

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

if TYPE_CHECKING:
    from eidos_factory.workflows.executor import (
        CliEidosVerifier,
        EidosVerifierProtocol,
        FactoryStageExecutor,
        FilesystemPatchArtifactStore,
        HoldoutConfig,
        IndexBlastRadiusProtocol,
        KubernetesStageSandboxRunner,
        LocalDockerSandboxRunner,
        PatchArtifactStore,
        PatchArtifactStoreProtocol,
        PostgresPatchArtifactStore,
        SandboxRunnerProtocol,
        StagedPatchArtifact,
        StageRunOutput,
        compute_artifact_digest,
        verify_and_fetch_pinned_spec_approval,
        verify_pinned_spec_approval,
    )
    from eidos_factory.workflows.worker import (
        FactoryActivities,
        StageExecutor,
        build_workers,
        run_workers,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "CliEidosVerifier": ("eidos_factory.workflows.executor", "CliEidosVerifier"),
    "EidosVerifierProtocol": ("eidos_factory.workflows.executor", "EidosVerifierProtocol"),
    "FactoryActivities": ("eidos_factory.workflows.worker", "FactoryActivities"),
    "FactoryStageExecutor": ("eidos_factory.workflows.executor", "FactoryStageExecutor"),
    "FilesystemPatchArtifactStore": ("eidos_factory.workflows.executor", "FilesystemPatchArtifactStore"),
    "HoldoutConfig": ("eidos_factory.workflows.executor", "HoldoutConfig"),
    "IndexBlastRadiusProtocol": ("eidos_factory.workflows.executor", "IndexBlastRadiusProtocol"),
    "KubernetesStageSandboxRunner": ("eidos_factory.workflows.executor", "KubernetesStageSandboxRunner"),
    "LocalDockerSandboxRunner": ("eidos_factory.workflows.executor", "LocalDockerSandboxRunner"),
    "PatchArtifactStore": ("eidos_factory.workflows.executor", "PatchArtifactStore"),
    "PatchArtifactStoreProtocol": ("eidos_factory.workflows.executor", "PatchArtifactStoreProtocol"),
    "PostgresPatchArtifactStore": ("eidos_factory.workflows.executor", "PostgresPatchArtifactStore"),
    "SandboxRunnerProtocol": ("eidos_factory.workflows.executor", "SandboxRunnerProtocol"),
    "StageExecutor": ("eidos_factory.workflows.worker", "StageExecutor"),
    "StageRunOutput": ("eidos_factory.workflows.executor", "StageRunOutput"),
    "StagedPatchArtifact": ("eidos_factory.workflows.executor", "StagedPatchArtifact"),
    "build_workers": ("eidos_factory.workflows.worker", "build_workers"),
    "compute_artifact_digest": ("eidos_factory.workflows.executor", "compute_artifact_digest"),
    "run_workers": ("eidos_factory.workflows.worker", "run_workers"),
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
    "WorkflowMode",
    "WorkflowStatus",
    "build_retry_policy",
    "build_workers",
    "compute_artifact_digest",
    "provider_task_queue",
    "run_workers",
    "verify_and_fetch_pinned_spec_approval",
    "verify_pinned_spec_approval",
]
