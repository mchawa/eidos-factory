---
type: tech/component
id: CMP-GATEKEEPER-HOLDOUT
title: "Out-of-Repo Holdout Verification Gate"
container: CNT-FACTORY-GATEKEEPER
status: active
source_path: "packages/factory-core/src/eidos_factory/gatekeeper/holdout.py"
domain: DOM-GOVERNANCE
---
# Component: Out-of-Repo Holdout Verification Gate

## Responsibility
Executes an external holdout verification command strictly outside the builder's `workspace_dir` (`shell=False`), defaulting to hardened `--network none --read-only --cap-drop ALL` Docker container isolation (`build_holdout_docker_command`, `DockerHoldoutConfig`) with explicit opt-in host mode (`allow_unsafe_host_exec=True`), stripping ambient forge tokens, database DSNs, model API keys, and host `HOME`, and terminating process groups on timeout.

## Public Surface
- `DockerHoldoutConfig`
- `HoldoutSuiteResult`
- `build_holdout_docker_command`
- `run_holdout_suite`
