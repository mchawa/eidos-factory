---
type: tech/component
id: CMP-RUNNER-K8S
title: "Kubernetes Ephemeral Job Sandbox Runner"
container: CNT-FACTORY-RUNNER
status: active
source_path: "packages/factory-core/src/factory_core/runner/k8s_runner.py"
domain: DOM-ORCHESTRATION
---
# Component: Kubernetes Ephemeral Job Sandbox Runner

## Responsibility
Implements `KubernetesSandboxRunner`, executing ACP-only `HarnessAdapter` coding sessions (`GooseAdapter` and `OpenCodeAdapter`) inside ephemeral, hardened Kubernetes `batch/v1` Jobs via `/opt/eidos/bin/eidos_acp_runner.py` over HTTPS with TLS verification and per-request projected ServiceAccount Bearer token loading (`_DynamicBearerAuth`, surviving kubelet 1h token rotations and IPv6 cluster hosts). Serializes non-secret ACP request config (`command`, `prompt`, `allowed_builtins`, `allowed_tool_kinds`, HTTP `mcp_servers`, and `secret_env_keys` including `EIDOS_FACTORY_INDEX_TOKEN`) into a `<1 MiB` ConfigMap, validates `index_read_secret_name` with `_DNS_SUBDOMAIN_RE` and `"control"` rejection in both `K8sRunConfig` and `build_k8s_job_manifest`, binds only declared active provider, declared MCP `auth_token_env`, and optional `EIDOS_FACTORY_URL` / `EIDOS_FACTORY_INDEX_TOKEN` credentials via explicit `secretKeyRef` referencing dedicated non-control Secrets (never `envFrom`, never control-plane Secrets, never `FACTORY_API_TOKEN`), supports an optional hardened initContainer pulling a verified read-only `index-snapshot` (`GET /v1/repos/{repo_id}/index-snapshot`, wire and uncompressed SHA-256 verified, fail-open) into `/workspace/eidos/.cache/index.db`, excludes `eidos/.cache` and `eidos/.cache/**` from both `git ls-files` and `git diff` in `main_script`, validates clone URLs via `validate_clone_url`, enforces `runAsNonRoot: true`, numeric `runAsUser >= 1`, `readOnlyRootFilesystem: true`, `seccompProfile: RuntimeDefault`, `capabilities.drop: ["ALL"]`, `automountServiceAccountToken: false`, optional `runtimeClassName` (default `gvisor`), writable `/workspace`/`/tmp`/`/home/worker` `emptyDir` mounts, single-commit root Git bundle or `https://` `REPO_BASE_SHA` clone + `refs/eidos-factory/seed-base` multi-commit `seed.diff` ConfigMap workspace seeding, per-run 32-hex nonced `STDOUT`/`STDERR`/`PATCH` markers (`parse_k8s_patch_output`), fail-closed log retrieval, and unconditional Job + ConfigMap cleanup in `finally:`.

## Public Surface
- `K8sRunConfig`
- `K8sJobResult`
- `build_k8s_job_manifest`
- `parse_k8s_patch_output`
- `KubernetesSandboxRunner`
