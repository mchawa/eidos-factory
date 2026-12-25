---
type: tech/container
id: CNT-FACTORY-RUNNER
title: "Isolated Sandbox Execution Runner"
status: active
container_type: library
runtime: "Python 3.11+ / Git / Docker"
source_path: "src/eidos_factory/runner"
domain: DOM-ORCHESTRATION
tier: core

contracts:
  provides: []
  consumes: []
---
# Container: Isolated Sandbox Execution Runner

## Architectural Boundary
Core sandbox execution container wrapping `HarnessAdapter` runs over self-contained detached Git clones inside ephemeral resource-bounded containers (`LocalDockerRunner` in Phase 1; Kubernetes `agent-sandbox` + gVisor in Phase 3) and emitting `patch.diff` and receipt artifacts.

## Public Surface
- `DockerRunConfig`
- `LocalDockerRunner`
- `SandboxRunPlan`
- `SandboxRunResult`
- `build_docker_command`
- `extract_git_patch`
- `prepare_isolated_clone`
