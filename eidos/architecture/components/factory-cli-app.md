---
type: tech/component
id: CMP-FACTORY-CLI-APP
title: "Typer CLI Application"
container: CNT-FACTORY-CLI
status: active
source_path: "packages/factory-core/src/eidos_factory/cli.py"
domain: DOM-ORCHESTRATION
---
# Component: Typer CLI Application

## Responsibility
Exposes the `eidos-factory` command-line entrypoint with Rich help panels, deterministic `--json` output for CI and automation scripts, and `--runner local-docker|k8s` worker wiring (`CTR-FACTORY-CLI` `0.8.0`).

## Public Surface
- `app`
- `config_app`
- `main`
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
