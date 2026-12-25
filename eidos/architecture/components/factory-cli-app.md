---
type: tech/component
id: CMP-FACTORY-CLI-APP
title: "Typer CLI Application"
container: CNT-FACTORY-CLI
status: active
source_path: "src/eidos_factory/cli.py"
domain: DOM-ORCHESTRATION
---
# Component: Typer CLI Application

## Responsibility
Exposes the `eidos-factory` command-line entrypoint with Rich help panels and deterministic `--json` output for CI and automation scripts.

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
- `serve_index`
- `metrics_cmd`
- `serve_worker`
- `db_upgrade`
