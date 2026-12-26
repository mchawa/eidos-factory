---
type: tech/component
id: CMP-WORKFLOW-STAGE-EXECUTOR
title: "Concrete Zero-LLM-SDK StageExecutor & Artifact Store"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "apps/worker/src/eidos_factory/workflows/executor.py"
domain: DOM-ORCHESTRATION
---
# Component: Concrete Zero-LLM-SDK StageExecutor & Artifact Store

## Responsibility
Implements `FactoryStageExecutor` coordinating isolated sandboxes (`LocalDockerSandboxRunner` and `KubernetesStageSandboxRunner`), repository `workers/<role>/worker.md` prompt template loading (stripping YAML frontmatter and rejecting symlinks/traversal), SHA-pinned Option 1 Draft PR spec re-hashing and fetch (`verify_and_fetch_pinned_spec_approval`, `verify_pinned_spec_approval`), Stage 2 seeded SpecDelta workspaces and Stage 3 patched read-only reviewer workspaces, explicit provider/model routing with bound `expected_repo_id` checks, 1-hop `IndexBlastRadiusProtocol` lock expansion, PostgreSQL operational state/run/audit recording (`FactoryStateStore`), Direct Mode non-draft PR execution, deterministic Eidos CLI checks (`CliEidosVerifier` honoring `strict_drift`/`fail_on_warnings`), optional out-of-repo holdout execution, strict JSON / single-fence / JSONL independent review verdict parsing, `PatchArtifactStoreProtocol` (`PostgresPatchArtifactStore` and `FilesystemPatchArtifactStore` / `PatchArtifactStore` with `0o700`/`0o600` perms and TTL pruning), separated `publish_commit_statuses`, and isolated `run_delta_archive` PR creation with zero LLM SDK imports (`POL-ZERO-LLM-SDKS`).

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
- `IndexBlastRadiusProtocol`
- `FactoryStageExecutor`
- `verify_and_fetch_pinned_spec_approval`
- `verify_pinned_spec_approval`
