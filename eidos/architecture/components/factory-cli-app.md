---
type: tech/component
id: CMP-FACTORY-CLI-APP
title: "Typer CLI Application"
container: CNT-FACTORY-CLI
status: active
source_path: "packages/factory-core/src/factory_core/cli.py"
domain: DOM-ORCHESTRATION
---
# Component: Typer CLI Application

## Responsibility
Exposes the `eidos-factory` command-line entrypoint with Rich help panels, deterministic `--json` output, PostgreSQL-backed cold-start handling across `serve-intake`, `serve-console-api`, and `serve-worker` (zero `--config` file flags), optional `--repo` on `serve-worker` for dynamic multi-repo pods cloning isolated temp workspaces per job, idempotent first-boot seeding inside `db-upgrade` and `serve-*` boot, `--runner local-docker|k8s` worker wiring, `GitWaveMergeDriver` registration, PostgreSQL `LISTEN/NOTIFY` wiring for `serve-console-api`, and friendly optional-app `ModuleNotFoundError` diagnostics (`CTR-FACTORY-CLI` `0.14.0`).

## Public Surface
- `app`
- `main`
- `info`
- `spec_hash`
- `serve_intake`
- `serve_console_api`
- `serve_index`
- `metrics_cmd`
- `serve_worker`
- `db_upgrade`
