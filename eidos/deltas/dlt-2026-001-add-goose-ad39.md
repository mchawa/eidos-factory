---
type: delta/mutation
id: DLT-2026-001-ADD-GOOSE-AD39
title: "Add Goose harness adapter, local Docker runner, and protected-path gate"
status: applied
intent:
  kind: feature
  motivation: "Deliver the Phase 1 vertical slice: execute Goose (Apache-2.0, Linux Foundation AAIF) headlessly via CLI or ACP inside an isolated local Docker + git worktree sandbox with zero forge credentials, extract patch.diff, and enforce x-eidos.protected_paths outside the sandbox."
mutations:
  - operation: add
    target: CNT-FACTORY-ADAPTERS
    details: "Promote src/eidos_factory/adapters to standalone active container CNT-FACTORY-ADAPTERS (tier: extensibility)."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/adapters"
        status: "active"
  - operation: add
    target: CNT-FACTORY-RUNNER
    details: "Promote src/eidos_factory/runner to standalone active container CNT-FACTORY-RUNNER (tier: core)."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/runner"
        status: "active"
  - operation: modify
    target: CNT-FACTORY-CONTROL-PLANE
    details: "Remove src/eidos_factory/adapters and src/eidos_factory/runner now owned by standalone Phase 1 containers."
    expect:
      frontmatter:
        status: "planned"
      body:
        not_contains:
          - "`adapters`"
          - "`runner`"
  - operation: add
    target: CMP-ADAPTER-PROTOCOL
    details: "Define HarnessAdapter protocol and Pydantic request/result/usage models in src/eidos_factory/adapters/base.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/adapters/base.py"
      body:
        contains:
          - "HarnessAdapter"
  - operation: add
    target: CMP-ADAPTER-GOOSE
    details: "Implement GooseAdapter supporting goose run JSON mode and goose acp JSON-RPC 2.0 stdio protocol in src/eidos_factory/adapters/goose.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/adapters/goose.py"
      body:
        contains:
          - "GooseAdapter"
  - operation: add
    target: CMP-RUNNER-LOCAL-DOCKER
    details: "Implement LocalDockerRunner managing ephemeral git worktrees, hardened docker run argv, and patch.diff extraction in src/eidos_factory/runner/docker_runner.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/runner/docker_runner.py"
      body:
        contains:
          - "LocalDockerRunner"
  - operation: add
    target: CMP-GATEKEEPER-PROTECTED-PATHS
    details: "Implement extract_patch_paths and find_protected_path_violations in src/eidos_factory/gatekeeper/protected_paths.py."
    expect:
      frontmatter:
        source_path: "src/eidos_factory/gatekeeper/protected_paths.py"
      body:
        contains:
          - "find_protected_path_violations"
  - operation: modify
    target: CNT-FACTORY-GATEKEEPER
    details: "Expose extract_patch_paths and find_protected_path_violations on CNT-FACTORY-GATEKEEPER Public Surface."
    expect:
      body:
        contains:
          - "find_protected_path_violations"
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Add eidos-factory run command supporting --dry-run, --mode cli|acp, and JSON receipts (0.2.0)."
    expect:
      frontmatter:
        version: "0.2.0"
      body:
        contains:
          - "eidos-factory run"
  - operation: modify
    target: SYS-EIDOS-FACTORY
    details: "Record DEC-SYS-HARNESS-GOOSE selecting aaif-goose/goose (Apache-2.0) as the default harness."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-SYS-HARNESS-GOOSE"
  - operation: add
    target: CAP-SANDBOXED-EXECUTION
    details: "Add CAP-SANDBOXED-EXECUTION with secret-allowlist, no-shell-injection, docker-env-passthrough, and protected-path invariants."
    expect:
      frontmatter:
        technical.invariants.id:
          - "INV-ADAPTER-SECRET-ALLOWLIST"
          - "INV-ADAPTER-NO-SHELL-INJECTION"
          - "INV-RUNNER-NO-SECRET-VALUES-IN-ARGV"
          - "INV-GATEKEEPER-PROTECTED-PATHS"
  - operation: add
    target: INV-ADAPTER-SECRET-ALLOWLIST
    details: "Bind INV-ADAPTER-SECRET-ALLOWLIST to tests/test_goose_adapter.py::test_build_env_forwards_only_allowed_secret."
    expect:
      frontmatter:
        rule: "api_key_env"
        test_binding: "tests/test_goose_adapter.py::test_build_env_forwards_only_allowed_secret"
  - operation: add
    target: INV-ADAPTER-NO-SHELL-INJECTION
    details: "Bind INV-ADAPTER-NO-SHELL-INJECTION to tests/test_goose_adapter.py::test_goose_cli_command_and_acp_stdio_lifecycle."
    expect:
      frontmatter:
        rule: "shell=False"
        test_binding: "tests/test_goose_adapter.py::test_goose_cli_command_and_acp_stdio_lifecycle"
  - operation: add
    target: INV-RUNNER-NO-SECRET-VALUES-IN-ARGV
    details: "Bind INV-RUNNER-NO-SECRET-VALUES-IN-ARGV to tests/test_docker_runner.py::test_docker_command_never_embeds_secret_values."
    expect:
      frontmatter:
        rule: "never embed secret values"
        test_binding: "tests/test_docker_runner.py::test_docker_command_never_embeds_secret_values"
  - operation: add
    target: INV-GATEKEEPER-PROTECTED-PATHS
    details: "Bind INV-GATEKEEPER-PROTECTED-PATHS to tests/test_protected_paths.py::test_protected_paths_detects_violations_and_traversal."
    expect:
      frontmatter:
        rule: "protected_paths"
        test_binding: "tests/test_protected_paths.py::test_protected_paths_detects_violations_and_traversal"
vcs:
  branch: main
  base_commit: b53f20f2c6b00a1e25d5b0d3d88bdafde5e7cadc
---
# SpecDelta: Add Goose harness adapter, local Docker runner, and protected-path gate

## Problem Statement
Phase 0 bootstrapped `factory.yaml` validation and canonical contract hashing, but `eidos-factory` cannot yet execute a headless coding agent inside an isolated sandbox, extract a `patch.diff`, or reject edits to protected paths outside the sandbox.

## Proposed Specification Changes
- Graduate `src/eidos_factory/adapters` and `src/eidos_factory/runner` out of `CNT-FACTORY-CONTROL-PLANE` into active `CNT-FACTORY-ADAPTERS` and `CNT-FACTORY-RUNNER`.
- Add `CMP-ADAPTER-PROTOCOL`, `CMP-ADAPTER-GOOSE`, `CMP-RUNNER-LOCAL-DOCKER`, and `CMP-GATEKEEPER-PROTECTED-PATHS`.
- Bump `CTR-FACTORY-CLI` to `0.2.0` with `eidos-factory run`.
- Record `DEC-SYS-HARNESS-GOOSE` in `SYS-EIDOS-FACTORY`.
- Add `CAP-SANDBOXED-EXECUTION` with four test-bound security invariants.

## Implementation Plan
1. **Adapters (`CNT-FACTORY-ADAPTERS`)**: Implement `src/eidos_factory/adapters/base.py`, `src/eidos_factory/adapters/goose.py` (CLI JSON mode + ACP JSON-RPC 2.0 stdio client), and `src/eidos_factory/adapters/__init__.py`.
2. **Runner (`CNT-FACTORY-RUNNER`)**: Implement `src/eidos_factory/runner/docker_runner.py` (ephemeral detached `git worktree`, hardened `docker run` argv with key-name-only `-e`, artifact capture, `patch.diff` extraction) and `src/eidos_factory/runner/__init__.py`.
3. **Gatekeeper (`CNT-FACTORY-GATEKEEPER`)**: Implement `src/eidos_factory/gatekeeper/protected_paths.py` and re-export from `src/eidos_factory/gatekeeper/__init__.py`.
4. **CLI & Dockerfile**: Extend `src/eidos_factory/cli.py` with `run` (`CNT-FACTORY-CLI` / `CMP-FACTORY-CLI-APP` covered via `CTR-FACTORY-CLI`; `CMP-FACTORY-CLI-APP` updated for Public Surface `run_ticket`), and update `docker/Dockerfile` to install `goose` CLI (`CONFIGURE=false`).
5. **Living Specs & Tests**: Update specs, add `tests/test_goose_adapter.py`, `tests/test_docker_runner.py`, `tests/test_protected_paths.py`, and extend `tests/test_cli.py`. Verify with `ruff`, `ty`, `pytest --cov`, `eidos delta verify`, diff review, `eidos delta apply`, and `eidos drift`.

## Non-Goals
- No Temporal/Hatchet workflow engine or Kubernetes `agent-sandbox` manifests yet (Phase 3).
- No GitHub App / GitLab Forge Broker push logic yet (Phase 2).
- No OpenCode adapter yet (follow-up delta if needed for multi-harness reviewer diversity).
