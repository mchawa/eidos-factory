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
Exposes the `eidos-factory` command-line entrypoint with Rich help panels, deterministic `--json` output for CI and automation scripts, `--runner local-docker|k8s` worker wiring with out-of-repo holdout configuration (`--holdout-dir`, `--holdout-command`, `--holdout-timeout`, and `x-eidos.holdout` fallback failing closed under `--runner k8s`), `GitWaveMergeDriver` registration, PostgreSQL `LISTEN/NOTIFY` wiring for `serve-console-api`, and friendly optional-app `ModuleNotFoundError` diagnostics (`CTR-FACTORY-CLI` `0.10.0`).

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
