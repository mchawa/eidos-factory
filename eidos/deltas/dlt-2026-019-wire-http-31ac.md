---
type: delta/mutation
id: DLT-2026-019-WIRE-HTTP-31AC
title: "Wire HTTP index-service blast-radius client in serve-worker"
status: applied
intent:
  kind: enabler
  motivation: "Restore k-hop blast:<dep_id> lock expansion in containerized worker deployments via HttpIndexBlastRadiusClient and --index-service-url / INDEX_SERVICE_URL without re-introducing peer-service dependencies on index-service, and clean dead edit_uri config in docs/zensical.toml."
mutations:
  - operation: modify
    target: CTR-FACTORY-CLI
    details: "Bump CTR-FACTORY-CLI to 0.12.0 adding --index-service-url and --api-token-env to serve-worker."
    expect:
      frontmatter:
        version: "0.12.0"
      body:
        contains:
          - "--index-service-url"
          - "--api-token-env"
          - "HttpIndexBlastRadiusClient"
  - operation: modify
    target: CNT-FACTORY-WORKFLOWS
    details: "Expose HttpIndexBlastRadiusClient lazily from worker/__init__.py and document HTTP blast-radius lock expansion."
    expect:
      body:
        contains:
          - "HttpIndexBlastRadiusClient"
  - operation: modify
    target: CMP-WORKFLOW-STAGE-EXECUTOR
    details: "Add HttpIndexBlastRadiusClient implementing IndexBlastRadiusProtocol in apps/worker/src/worker/services/executor.py."
    expect:
      body:
        contains:
          - "HttpIndexBlastRadiusClient"
  - operation: modify
    target: ARCH-EIDOS-FACTORY
    details: "Record documented 1-entry ratchet_baseline and DEC-ARCH-BLAST-RADIUS-ROUTE-COLLISION for the eidos-ai POST /v1/blast-radius ast_http collision false positive."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-ARCH-BLAST-RADIUS-ROUTE-COLLISION"
  - operation: modify
    target: CNT-FACTORY-CONTRACTS
    details: "Add stdlib-only validate_index_service_url helper shared by serve-worker and HttpIndexBlastRadiusClient."
    expect:
      body:
        contains:
          - "validate_index_service_url"
  - operation: modify
    target: CMP-CORE-CONTRACTS
    details: "Expose validate_index_service_url in factory_core.contracts.index."
    expect:
      body:
        contains:
          - "validate_index_service_url"
vcs:
  branch: main
  base_commit: 1d53bf6d1ea20c01b69d340abf03c49fc8477188
---
# SpecDelta: Wire HTTP index-service blast-radius client in serve-worker

## Problem Statement
After `DLT-2026-018-DROP-EIDOS-8EE8` decoupled `apps/worker` from `eidos-factory-index-service`, containerized workers warned and skipped k-hop `blast:<dep_id>` lock expansion during Stage 1 planning because `serve-worker` had no HTTP client option for `index-service`. Additionally, `docs/zensical.toml` retained a dead `edit_uri` setting after `content.action.edit` and `content.action.view` were removed.

## Proposed Specification Changes
- Add `HttpIndexBlastRadiusClient` (using existing `httpx`, `orjson`, and `factory_core.contracts.index.IndexServiceError`) to `apps/worker/src/worker/services/executor.py` (`CMP-WORKFLOW-STAGE-EXECUTOR`) and re-export it lazily from `apps/worker/src/worker/__init__.py` (`CNT-FACTORY-WORKFLOWS`).
- Add `--index-service-url` (with `INDEX_SERVICE_URL` env fallback) and `--api-token-env` (default `FACTORY_API_TOKEN`) to `eidos-factory serve-worker` (`CTR-FACTORY-CLI` `0.12.0`).
- Wire `--index-service-url http://index-service:8081` and `FACTORY_API_TOKEN` into the control-plane `worker` definitions in `deploy/compose/docker-compose.yml` and `deploy/k8s/base/worker.yaml` (zero LLM API keys mounted; `NetworkPolicy` already permits `worker` -> `index-service:8081`).
- Remove dead `edit_uri` from `docs/zensical.toml`.

## Implementation Plan
1. Add `HttpIndexBlastRadiusClient` to `apps/worker/src/worker/services/executor.py` and lazy export in `apps/worker/src/worker/__init__.py`.
2. Add `--index-service-url` / `--api-token-env` to `serve-worker` in `packages/factory-core/src/factory_core/cli.py` (covered via `CTR-FACTORY-CLI`; validates `http://`/`https://` URLs with host, reports `index_service_url` in `--dry-run`, fails closed on missing token live, and falls back to local `ReadOnlyIndexService` or explicit warning when unset).
3. Wire `--index-service-url` and `FACTORY_API_TOKEN` in `deploy/compose/docker-compose.yml` and `deploy/k8s/base/worker.yaml` (covered via `tests/test_deploy_manifests.py`; no `INV-DEPLOY-ISOLATION` rule change), remove dead `edit_uri` in `docs/zensical.toml`, and update `apps/worker/docs/how-to/index.md`.
4. Add unit tests in `apps/worker/tests/test_executor.py`, `packages/factory-core/tests/test_cli.py`, and assertions in `tests/test_deploy_manifests.py`; re-run full `ruff`, `ty`, `pytest --cov` (`>=90%`), `zensical --strict`, `eidos delta verify`, diff review, `eidos delta apply`, and `eidos drift --uncommitted --json`.
