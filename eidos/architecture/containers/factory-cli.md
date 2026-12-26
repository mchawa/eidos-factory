---
type: tech/container
id: CNT-FACTORY-CLI
title: "Eidos Factory Command-Line Interface"
status: active
container_type: cli_app
runtime: "Python 3.14 / Typer / Rich / orjson"
source_path:
  - "packages/factory-core/src/eidos_factory/version.py"
  - "packages/factory-core/src/eidos_factory/cli.py"
domain: DOM-ORCHESTRATION
tier: presentation

contracts:
  provides:
    - "CTR-FACTORY-CLI"
  consumes: []
---
# Container: Eidos Factory Command-Line Interface

## Architectural Boundary
Presentation-tier Typer CLI wrapping configuration validation, metadata inspection, local runs, repository registration, serving endpoints, readiness metrics, and Alembic database migrations.

## Public Surface
- `app`
- `config_app`
- `info`
- `config_validate`
- `config_show`
- `run_ticket`
- `spec_hash`
- `register_repo`
- `serve_intake`
- `serve_console_api`
- `serve_index`
- `metrics_cmd`
- `serve_worker`
- `db_upgrade`
