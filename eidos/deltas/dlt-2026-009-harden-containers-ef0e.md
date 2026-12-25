---
type: delta/mutation
id: DLT-2026-009-HARDEN-CONTAINERS-EF0E
title: "Harden Containers, Kubernetes Job Sandbox Runner, Deploy Manifests, and Live Postgres CI"
status: applied
intent:
  kind: enabler
  motivation: >-
    Close Batch 3 deep-review findings across container supply-chain hardening, concrete Kubernetes
    ephemeral Job sandbox execution (`--runner k8s`), least-privilege Kubernetes RBAC and
    NetworkPolicies, Docker Compose readiness and registration, POSIX-safe `.agents/environment.json`,
    and live PostgreSQL 16 + strict Eidos drift CI gates.
mutations:
  - target: CMP-RUNNER-K8S
    operation: add
    details: "Add KubernetesSandboxRunner, K8sRunConfig, K8sJobResult, build_k8s_job_manifest, and parse_k8s_patch_output."
    expect:
      frontmatter:
        status: active
        container: CNT-FACTORY-RUNNER
        source_path: "src/eidos_factory/runner/k8s_runner.py"
      body:
        contains:
          - "`K8sRunConfig`"
          - "`KubernetesSandboxRunner`"
          - "`build_k8s_job_manifest`"
          - "`parse_k8s_patch_output`"
  - target: CNT-FACTORY-RUNNER
    operation: modify
    details: "Export Kubernetes sandbox runner surface and align default prebaked worker image to worker:0.1."
    expect:
      body:
        contains:
          - "ghcr.io/mchawa/eidos-factory/worker:0.1"
          - "`KubernetesSandboxRunner`"
  - target: CMP-RUNNER-LOCAL-DOCKER
    operation: modify
    details: "Align LocalDockerRunner default image with prebaked ghcr.io/mchawa/eidos-factory/worker:0.1."
    expect:
      body:
        contains:
          - "ghcr.io/mchawa/eidos-factory/worker:0.1"
  - target: CMP-FACTORY-CONFIG-SCHEMA
    operation: modify
    details: "Align RunnerLimitsConfig.prebaked_image default with ghcr.io/mchawa/eidos-factory/worker:0.1."
    expect:
      body:
        contains:
          - "ghcr.io/mchawa/eidos-factory/worker:0.1"
  - target: CMP-WORKFLOW-STAGE-EXECUTOR
    operation: modify
    details: "Add KubernetesStageSandboxRunner implementing SandboxRunnerProtocol over KubernetesSandboxRunner."
    expect:
      body:
        contains:
          - "`KubernetesStageSandboxRunner`"
  - target: CNT-FACTORY-WORKFLOWS
    operation: modify
    details: "Export KubernetesStageSandboxRunner from eidos_factory.workflows via lazy PEP 562 __getattr__."
    expect:
      body:
        contains:
          - "`KubernetesStageSandboxRunner`"
  - target: CMP-FACTORY-CLI-APP
    operation: modify
    details: "Wire --runner local-docker|k8s and Kubernetes sandbox flags into serve-worker."
    expect:
      body:
        contains:
          - "--runner local-docker|k8s"
  - target: CTR-FACTORY-CLI
    operation: modify
    details: "Bump CLI contract to 0.8.0 documenting serve-worker --runner local-docker|k8s and --k8s-* flags."
    expect:
      frontmatter:
        version: "0.8.0"
      body:
        contains:
          - "[--runner local-docker|k8s]"
          - "KubernetesStageSandboxRunner"
  - target: CAP-SANDBOXED-EXECUTION
    operation: modify
    details: "Register CMP-RUNNER-K8S and bind INV-K8S-SANDBOX-ISOLATION invariant."
    expect:
      body:
        contains:
          - "ephemeral Kubernetes Jobs"
  - target: CAP-HOSTED-FACTORY-RUNTIME
    operation: modify
    details: "Bind INV-DEPLOY-ISOLATION invariant covering Dockerfiles, K8s RBAC/manifests, Compose, and environment.json."
    expect:
      body:
        contains:
          - "serve-worker --runner k8s"
vcs:
  branch: main
  base_commit: a22533666c108654761f1aa15f017b64b406cbdd
---
# SpecDelta: Harden Containers, Kubernetes Job Sandbox Runner, Deploy Manifests, and Live Postgres CI

## Problem Statement
The deep review identified supply-chain risks in `docker/Dockerfile` (`curl | bash`, unpinned `uv`, root-owned `/workspace`), nonexistent default worker image references (`ghcr.io/mchawa/eidos/eidos:1`), absence of a concrete Kubernetes ephemeral Job runner behind `serve-worker`, missing K8s worker Deployment / RBAC / migration Job / CoreDNS `5353` NetworkPolicy rules, non-root `securityContext` gaps on Postgres/Temporal, `envFrom` multi-provider secret injection on worker sandboxes, missing Temporal healthcheck and `register-repo` bootstrap in Docker Compose, non-POSIX `pipefail` in `.agents/environment.json`, `ruff` version drift in `prek.toml`, and no live PostgreSQL 16 CI integration job or push-to-`main` Eidos drift gate.

## Proposed Specification Changes
- Add `CMP-RUNNER-K8S` (`src/eidos_factory/runner/k8s_runner.py`) implementing `KubernetesSandboxRunner`, `K8sRunConfig`, `K8sJobResult`, `build_k8s_job_manifest`, and `parse_k8s_patch_output`, plus `KubernetesStageSandboxRunner` in `CMP-WORKFLOW-STAGE-EXECUTOR` and `--runner local-docker|k8s` in `CTR-FACTORY-CLI` `0.8.0`.
- Align default worker image references to `ghcr.io/mchawa/eidos-factory/worker:0.1` across configs, schemas, manifests, and runners, and harden both Dockerfiles with pinned `uv==0.13.13` and SHA-256 verified Goose release tarballs.
- Harden Kubernetes manifests (`postgres.yaml`, `temporal.yaml`, `intake.yaml`, `index-service.yaml`, `worker-sandbox-template.yaml`, `networkpolicy.yaml`, `kustomization.yaml`) and add `migrate-job.yaml` and least-privilege `worker.yaml` (zero `secrets` RBAC access, zero LLM keys in control-plane Pod env).
- Harden Docker Compose (`temporal` healthcheck, `migrate` running `db-upgrade && register-repo`, `worker` profile) and `.agents/environment.json` (POSIX `set -eu`, pinned `uv` `0.13.13` and `eidos-ai==1.2.0`).
- Add live `postgres:16-alpine` integration job (`tests/test_postgres_live.py`) to `.github/workflows/ci.yml`, align `prek.toml` `ruff-pre-commit` to `v0.17.8`, and run strict `eidos validate` + `eidos drift` on `push` to `main` and `pull_request` in `.github/workflows/eidos-drift.yml`.
- Bind `INV-K8S-SANDBOX-ISOLATION` and `INV-DEPLOY-ISOLATION` invariants to dedicated tests.

## Implementation Plan
1. Harden `docker/Dockerfile` and `docker/Dockerfile.control-plane`, and unify default worker image refs to `ghcr.io/mchawa/eidos-factory/worker:0.1`.
2. Implement `src/eidos_factory/runner/k8s_runner.py`, `KubernetesStageSandboxRunner`, and `serve-worker --runner local-docker|k8s`.
3. Update Kubernetes base manifests (`postgres.yaml`, `temporal.yaml`, `intake.yaml`, `index-service.yaml`, `worker-sandbox-template.yaml`, `networkpolicy.yaml`, `kustomization.yaml`), add `migrate-job.yaml` and `worker.yaml`, harden `deploy/compose/docker-compose.yml`, and make `.agents/environment.json` POSIX-safe.
4. Update `prek.toml`, `pyproject.toml`, `.github/workflows/ci.yml`, `.github/workflows/eidos-drift.yml`, and add `tests/test_postgres_live.py`, `tests/test_k8s_runner.py`, and updated `tests/test_deploy_manifests.py` & `tests/test_cli.py`.
5. Co-evolve all affected living specs, verify lint/typecheck/pytest/eidos validate/delta verify/drift, run a fresh read-only diff audit, apply `DLT-2026-009-HARDEN-CONTAINERS-EF0E`, and verify green GitHub Actions CI (including live PostgreSQL 16 integration and Eidos drift gate).
