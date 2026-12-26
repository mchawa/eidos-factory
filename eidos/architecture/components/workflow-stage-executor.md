---
type: tech/component
id: CMP-WORKFLOW-STAGE-EXECUTOR
title: "Concrete Zero-LLM-SDK StageExecutor & Artifact Store"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path:
  - "apps/worker/src/worker/services/artifacts.py"
  - "apps/worker/src/worker/services/sandboxes.py"
  - "apps/worker/src/worker/services/executor.py"
domain: DOM-ORCHESTRATION
---
# Component: Concrete Zero-LLM-SDK StageExecutor & Artifact Store

## Responsibility
Modularized across `artifacts.py` (`PatchArtifactStoreProtocol`, `PostgresPatchArtifactStore`, `FilesystemPatchArtifactStore` / `PatchArtifactStore`, `StagedPatchArtifact`, `compute_artifact_digest`), `sandboxes.py` (`StageRunOutput`, `SandboxRunnerProtocol`, `LocalDockerSandboxRunner`, `KubernetesStageSandboxRunner`, `EidosVerifierProtocol`, `CliEidosVerifier`), and `executor.py` (`FactoryStageExecutor`, `HoldoutConfig`, `HttpIndexBlastRadiusClient`, `IndexBlastRadiusProtocol`, `verify_and_fetch_pinned_spec_approval`, `verify_pinned_spec_approval`). Coordinates isolated sandboxes, repository `workers/<role>/worker.md` prompt template loading (stripping YAML frontmatter and rejecting symlinks/traversal), SHA-pinned Option 1 Draft PR spec re-hashing and fetch, Stage 2 seeded SpecDelta workspaces and Stage 3 patched read-only reviewer workspaces, explicit provider/model routing with bound `expected_repo_id` checks, 1-hop `IndexBlastRadiusProtocol` lock expansion, PostgreSQL operational state/run/audit recording (`FactoryStateStore`), Direct Mode non-draft PR execution, deterministic Eidos CLI checks (`CliEidosVerifier` honoring `strict_drift`/`fail_on_warnings`), optional out-of-repo holdout execution, strict JSON / single-fence / JSONL independent review verdict parsing, separated `publish_commit_statuses`, and isolated `run_delta_archive` PR creation with zero LLM SDK imports (`POL-ZERO-LLM-SDKS`).

## Public Surface
- `StageRunOutput`
- `SandboxRunnerProtocol`
- `EidosVerifierProtocol`
- `LocalDockerSandboxRunner`
- `KubernetesStageSandboxRunner`
- `CliEidosVerifier`
- `StagedPatchArtifact`
- `PatchArtifactStoreProtocol`
- `PatchArtifactStore`
- `FilesystemPatchArtifactStore`
- `PostgresPatchArtifactStore`
- `compute_artifact_digest`
- `HoldoutConfig`
- `HttpIndexBlastRadiusClient`
- `IndexBlastRadiusProtocol`
- `FactoryStageExecutor`
- `verify_and_fetch_pinned_spec_approval`
- `verify_pinned_spec_approval`
