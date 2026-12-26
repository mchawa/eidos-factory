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
Modularized across `artifacts.py` (`PatchArtifactStoreProtocol`, `PostgresPatchArtifactStore`, `FilesystemPatchArtifactStore` / `PatchArtifactStore`, `StagedPatchArtifact`, `compute_artifact_digest`), `sandboxes.py` (`StageRunOutput`, `SandboxRunnerProtocol`, `LocalDockerSandboxRunner`, `KubernetesStageSandboxRunner`, `EidosVerifierProtocol`, `CliEidosVerifier`, `clone_remote_repo_isolated`), and `executor.py` (`FactoryStageExecutor`, `HoldoutConfig`, `HttpIndexBlastRadiusClient`, `IndexBlastRadiusProtocol`, `verify_and_fetch_pinned_spec_approval`, `verify_pinned_spec_approval`). Coordinates isolated ACP-only sandboxes carrying `harness_name`, `allowed_builtins`, `allowed_tool_kinds`, and HTTP `mcp_servers`, wraps every stage run in atomic PostgreSQL `runtime_leases` acquire/heartbeat/release (cancelling running sandboxes on lease loss), records `agent_profile_id`/`agent_version`/`mcp_snapshot` in `worker_runs`, clones repositories dynamically by validated `clone_url` using ephemeral `0o700` `GIT_ASKPASS` credentials when no static `repo_path` is mounted, runs optional `triage_ticket`, embeds starter prompt defaults (`DEFAULT_STARTER_PROMPTS` from `factory_core.db.seed`), SHA-pinned Option 1 Draft PR spec re-hashing and fetch, Stage 2 seeded SpecDelta workspaces and Stage 3 patched read-only reviewer workspaces, 1-hop `IndexBlastRadiusProtocol` lock expansion, Direct Mode non-draft PR execution, deterministic Eidos CLI checks (`CliEidosVerifier` honoring `strict_drift`/`fail_on_warnings`), optional out-of-repo holdout execution, strict JSON / single-fence / JSONL independent review verdict parsing, separated `publish_commit_statuses`, and isolated `run_delta_archive` PR creation with zero LLM SDK imports (`POL-ZERO-LLM-SDKS`).

## Public Surface
- `StageRunOutput`
- `SandboxRunnerProtocol`
- `EidosVerifierProtocol`
- `LocalDockerSandboxRunner`
- `KubernetesStageSandboxRunner`
- `CliEidosVerifier`
- `clone_remote_repo_isolated`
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
