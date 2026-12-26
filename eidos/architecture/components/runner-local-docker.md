---
type: tech/component
id: CMP-RUNNER-LOCAL-DOCKER
title: "Local Docker & Worktree Sandbox Runner"
container: CNT-FACTORY-RUNNER
status: active
source_path: "packages/factory-core/src/factory_core/runner/docker_runner.py"
domain: DOM-ORCHESTRATION
---
# Component: Local Docker & Worktree Sandbox Runner

## Responsibility
Implements `LocalDockerRunner` (defaulting to `ghcr.io/mchawa/eidos-factory/worker:0.1`), maintaining a host-owned detached Git clone outside the container mount so host `git` never executes against sandbox-writable `.git/` config, mirroring only regular non-symlink working-tree files for patch extraction, forwarding declared provider and `mcp_servers` `auth_token_env` env vars via `0o600` `--env-file` (or `-e KEY` in dry-run plans) with `--read-only`, `--ipc none`, `--memory-swap`, and `--mount`, executing every `HarnessAdapter` interactively over ACP stdio (`-i`, `run_acp_process`); redacts all forwarded secret values from persisted logs and enforces timeouts via `docker kill`/`rm -f`.

## Public Surface
- `DockerRunConfig`
- `SandboxRunPlan`
- `SandboxRunResult`
- `build_docker_command`
- `prepare_isolated_clone`
- `extract_git_patch`
- `LocalDockerRunner`
