---
type: tech/component
id: CMP-RUNNER-LOCAL-DOCKER
title: "Local Docker & Worktree Sandbox Runner"
container: CNT-FACTORY-RUNNER
status: active
source_path: "src/eidos_factory/runner/docker_runner.py"
domain: DOM-ORCHESTRATION
---
# Component: Local Docker & Worktree Sandbox Runner

## Responsibility
Implements `LocalDockerRunner`, creating self-contained detached Git clones with remotes stripped, assembling hardened `docker run` argv that passes environment keys by name only (`-e KEY`), enforcing timeouts via `docker kill`, and writing `patch.diff`, logs, and `receipt.json`.

## Public Surface
- `DockerRunConfig`
- `SandboxRunPlan`
- `SandboxRunResult`
- `build_docker_command`
- `prepare_isolated_clone`
- `extract_git_patch`
- `LocalDockerRunner`
