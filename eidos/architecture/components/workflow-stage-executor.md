---
type: tech/component
id: CMP-WORKFLOW-STAGE-EXECUTOR
title: "Concrete Zero-LLM-SDK StageExecutor & Artifact Store"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "src/eidos_factory/workflows/executor.py"
domain: DOM-ORCHESTRATION
---
# Component: Concrete Zero-LLM-SDK StageExecutor & Artifact Store

## Responsibility
Implements `FactoryStageExecutor` coordinating isolated sandboxes (`LocalDockerSandboxRunner`), SHA-pinned Option 1 Draft PR spec re-hashing (`verify_pinned_spec_approval`), Direct Mode execution, deterministic Eidos CLI checks (`CliEidosVerifier`), optional out-of-repo holdout execution, independent read-only review verdict parsing, `PatchArtifactStore` digest verification, and `ForgeBroker` publishing with zero LLM SDK imports (`POL-ZERO-LLM-SDKS`).

## Public Surface
- `StageRunOutput`
- `SandboxRunnerProtocol`
- `EidosVerifierProtocol`
- `LocalDockerSandboxRunner`
- `CliEidosVerifier`
- `StagedPatchArtifact`
- `PatchArtifactStore`
- `compute_artifact_digest`
- `HoldoutConfig`
- `FactoryStageExecutor`
- `verify_pinned_spec_approval`
