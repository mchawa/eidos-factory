---
type: tech/container
id: CNT-FACTORY-RUNNER
title: "Isolated Sandbox Execution Runner"
status: active
container_type: library
runtime: "Python 3.14 / Git / Docker / Kubernetes"
source_path: "packages/factory-core/src/eidos_factory/runner"
domain: DOM-ORCHESTRATION
tier: core

contracts:
  provides: []
  consumes: []
---
# Container: Isolated Sandbox Execution Runner

## Architectural Boundary
Core sandbox execution container wrapping `HarnessAdapter` runs over self-contained detached Git clones inside ephemeral resource-bounded containers (`LocalDockerRunner` for local Docker hosts and `KubernetesSandboxRunner` for hardened ephemeral Kubernetes `batch/v1` Jobs with gVisor `runtimeClassName`) using the prebaked `ghcr.io/mchawa/eidos-factory/worker:0.1` image and emitting verified unified patches and receipt artifacts.

## Public Surface
- `DockerRunConfig`
- `LocalDockerRunner`
- `SandboxRunPlan`
- `SandboxRunResult`
- `build_docker_command`
- `extract_git_patch`
- `prepare_isolated_clone`
- `K8sRunConfig`
- `K8sJobResult`
- `build_k8s_job_manifest`
- `parse_k8s_patch_output`
- `KubernetesSandboxRunner`
