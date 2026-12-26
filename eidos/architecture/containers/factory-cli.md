---
type: tech/container
id: CNT-FACTORY-CLI
title: "Eidos Factory Command-Line Interface"
status: active
container_type: cli_app
runtime: "Python 3.14 / Typer / Rich / orjson"
source_path:
  - "packages/factory-core/src/factory_core/version.py"
  - "packages/factory-core/src/factory_core/cli.py"
domain: DOM-ORCHESTRATION
tier: presentation

contracts:
  provides:
    - "CTR-FACTORY-CLI"
  consumes: []
---
# Container: Eidos Factory Command-Line Interface

## Architectural Boundary
Presentation-tier Typer CLI wrapping metadata inspection, SpecDelta hashing, DB-driven serving endpoints (`serve-intake`, `serve-console-api`, `serve-worker`, `serve-index`), one-shot snapshot builds (`build-index-snapshot`), readiness metrics, and Alembic database migrations with idempotent first-boot seeding.

## Public Surface
- `app`
- `info`
- `spec_hash`
- `serve_intake`
- `serve_console_api`
- `serve_index`
- `build_index_snapshot`
- `metrics_cmd`
- `serve_worker`
- `db_upgrade`
