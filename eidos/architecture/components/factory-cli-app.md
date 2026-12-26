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
Exposes the `eidos-factory` command-line entrypoint with Rich help panels, deterministic `--json` output, PostgreSQL-backed cold-start handling across `serve-intake` (with optional `--index-service-url` push rebuild dispatch), `serve-console-api` (with `--mode full|index-only` skipping Temporal in `index-only` mode and wiring `HttpIndexAdminClient`), and `serve-worker` (zero `--config` file flags, optional `--repo` for dynamic multi-repo pods, `--runner local-docker|k8s`, `--index-read-token-env`, and `--k8s-index-read-secret`), DB-free multi-repo `serve-index` (`--repo` optional, `--repos-config`, `--repo-id`, `--repo-slug`, `--repo-clone-url`, `--default-branch`, `--forge`, `--git-token-env`, `--webhook-secret-env`, `--snapshot-dir`, `--enable-embeddings`, `--model-dir`, `--history-depth`, `--max-snapshots`, `--read-token-env`, `--max-rebuild-queue`, `--poll-interval-seconds`), one-shot `build-index-snapshot` (`build_index_snapshot`), idempotent first-boot seeding inside `db-upgrade` and `serve-*` boot, `GitWaveMergeDriver` registration, PostgreSQL `LISTEN/NOTIFY` wiring for `serve-console-api`, and friendly optional-app `ModuleNotFoundError` diagnostics (`CTR-FACTORY-CLI` `0.15.0`).

## Public Surface
- `app`
- `main`
- `info`
- `spec_hash`
- `serve_intake`
- `serve_console_api`
- `serve_index`
- `build_index_snapshot`
- `metrics_cmd`
- `serve_worker`
- `db_upgrade`
