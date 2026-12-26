---
type: tech/component
id: CMP-RUNNER-K8S
title: "Kubernetes Ephemeral Job Sandbox Runner"
container: CNT-FACTORY-RUNNER
status: active
source_path: "packages/factory-core/src/eidos_factory/runner/k8s_runner.py"
domain: DOM-ORCHESTRATION
---
# Component: Kubernetes Ephemeral Job Sandbox Runner

## Responsibility
Implements `KubernetesSandboxRunner`, executing headless CLI `HarnessAdapter` coding sessions inside ephemeral, hardened Kubernetes `batch/v1` Jobs over HTTPS with TLS verification and per-request projected ServiceAccount Bearer token loading (`_DynamicBearerAuth`, surviving kubelet 1h token rotations and IPv6 cluster hosts). Forwards all validated adapter configuration env vars (`GOOSE_PROVIDER`, `GOOSE_MODEL`, `GOOSE_MODE`, `GOOSE_MAX_TURNS`, `GOOSE_MAX_TOOL_REPETITIONS`, `extra_env`), binds only the single active provider credential via `secretKeyRef` (never `envFrom`, rejecting control-plane Secret names and ACP mode), enforces `runAsNonRoot: true`, numeric `runAsUser >= 1`, `readOnlyRootFilesystem: true`, `seccompProfile: RuntimeDefault`, `capabilities.drop: ["ALL"]`, `automountServiceAccountToken: false`, optional `runtimeClassName` (default `gvisor`), writable `/workspace`/`/tmp`/`/home/worker` `emptyDir` mounts, single-commit root Git bundle or `https://` `REPO_BASE_SHA` clone + `refs/eidos-factory/seed-base` multi-commit `seed.diff` ConfigMap workspace seeding, per-run 32-hex nonced `STDOUT`/`STDERR`/`PATCH` markers (`parse_k8s_patch_output`), fail-closed log retrieval, and unconditional Job + ConfigMap cleanup in `finally:`.

## Public Surface
- `K8sRunConfig`
- `K8sJobResult`
- `build_k8s_job_manifest`
- `parse_k8s_patch_output`
- `KubernetesSandboxRunner`
