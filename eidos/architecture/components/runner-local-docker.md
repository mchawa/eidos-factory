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
Implements `LocalDockerRunner` (defaulting to `ghcr.io/mchawa/eidos-factory/worker:0.1`), maintaining a host-owned detached Git clone outside the container mount so host `git` never executes against sandbox-writable `.git/` config, optionally seeding a read-only `index-snapshot` (`GET /v1/repos/{repo_id}/index-snapshot`, wire and uncompressed SHA-256 verified with fail-open fallback) into the detached clone's `eidos/.cache/index.db`, mirroring only regular non-symlink working-tree files while explicitly skipping `eidos/.cache` and `eidos/.cache/` inside `_sync_sandbox_worktree_to_host_clone` during patch extraction, forwarding declared provider and `mcp_servers` `auth_token_env` env vars plus optional `EIDOS_FACTORY_URL` and read-only `EIDOS_FACTORY_INDEX_TOKEN` (injected directly inside `_write_env_file` from `index_read_token_env`, never via `AdapterRequest.extra_env` or `FACTORY_API_TOKEN`) via `0o600` `--env-file` (or `-e KEY` in dry-run plans) with `--read-only`, `--ipc none`, `--memory-swap`, and `--mount`, executing every `HarnessAdapter` interactively over ACP stdio (`-i`, `run_acp_process`), redacting all forwarded secret values including `EIDOS_FACTORY_INDEX_TOKEN` from persisted logs (`_redact_secrets_from_log` / `run_acp_fn`), and enforcing timeouts via `docker kill`/`rm -f`.

## Public Surface
- `DockerRunConfig`
- `SandboxRunPlan`
- `SandboxRunResult`
- `build_docker_command`
- `prepare_isolated_clone`
- `extract_git_patch`
- `LocalDockerRunner`
