---
type: tech/contract
id: CTR-FACTORY-CLI
title: "Eidos Factory CLI Contract"
status: active
version: "0.14.0"
container: CNT-FACTORY-CLI
specification_file: "packages/factory-core/src/factory_core/cli.py"
protocol: cli_args
---
# Contract: Eidos Factory CLI Interface

## Command Specifications

### `eidos-factory --version`
Displays the installed `eidos-factory` version and exits with code `0`.

### `eidos-factory info [--json]`
Displays control-plane metadata (`name`, `version`, `config_backend` set to `"postgresql"`, `default_harness`, `spec_approval_mode`) as a Rich table or JSON (`--json`).

### `eidos-factory spec-hash <DELTA_PATH> [--verify HASH] [--json]`
Computes or verifies the canonical SHA-256 Option 1 contract hash for a SpecDelta Markdown file using default `mutations`/`expect` sections. Exits `0` on success or matching `--verify` hash, and `1` on missing files, malformed frontmatter, or hash mismatch.

### `eidos-factory serve-intake [--host HOST] [--port PORT] [--api-token-env ENV] [--database-url-env ENV] [--reviewer-provider NAME]`
Starts the PostgreSQL-driven Starlette ticket submission API (`POST /v1/tickets`, supporting optional `provider`/`model` auto-resolution, `domain_tag`, `labels`, and `agent_overrides`, enforcing the shared PostgreSQL circuit breaker and returning `503` while `setup_completed=false`) and dynamic GitHub/GitLab webhook HTTP server (`POST /webhooks/github`, `POST /webhooks/gitlab`). Seeds first-boot defaults idempotently and fails closed if `eidos-factory-intake` is missing or required token or database DSN env vars are unset.

### `eidos-factory serve-console-api [--host HOST] [--port PORT] [--api-token-env ENV] [--database-url-env ENV] [--index-service-url URL] [--repo PATH]`
Starts the dedicated Bearer-authenticated Control-Plane Operator Console API (`CNT-FACTORY-CONSOLE-API`, default port `8082`) serving PostgreSQL-backed Setup Wizard, settings, secret allowlist metadata, repositories, providers, harnesses, HTTP-only MCPs, versioned agent profiles with revision rollback and utilization, priority allocation rules, read aggregations, multi-replica PostgreSQL `LISTEN/NOTIFY`-bridged SSE (`/v1/events/stream`), blast-radius previews, and audited mutating lifecycle controls. Boots cleanly when `setup_completed=false`, seeds defaults idempotently, and fails closed if `eidos-factory-console-api` is missing or required token/DSN env vars are unset.

### `eidos-factory serve-index [--repo PATH] [--host HOST] [--port PORT] [--eidos-binary BIN] [--api-token-env ENV]`
Starts the read-only Eidos context and blast-radius HTTP index service (`GET /healthz`, `POST /v1/context`, `POST /v1/blast-radius`) against a checkout whose `eidos/.cache` directory is writable for SQLite WAL mode.

### `eidos-factory metrics --input PATH [--current-concurrency N] [--min-samples N] [--min-merge-rate FLOAT] [--fail-on-rollback] [--json]`
Evaluates Phase 4 readiness metrics and the concurrency ramp ladder (`5 -> 25 -> 100 -> 500 -> 1000`) from a JSON array of `TicketMetricSample` objects. Exits `0` on valid evaluation (`2` when `--fail-on-rollback` is set and decision action is `rollback`, `1` on missing or invalid input).

### `eidos-factory serve-worker [--repo PATH] [--database-url-env ENV] [--artifact-backend postgres|filesystem] [--artifact-dir PATH] [--max-control-activities N] [--reviewer-provider NAME] [--reviewer-model ID] [--runner local-docker|k8s] [--k8s-namespace NS] [--k8s-runtime-class CLASS] [--k8s-worker-secret SECRET] [--k8s-repo-clone-url URL] [--holdout-dir PATH] [--holdout-command CMD] [--holdout-timeout N] [--index-service-url URL] [--api-token-env ENV] [--dry-run]`
Starts Temporal control-plane and per-provider workers configured purely from environment variables and PostgreSQL 18. `--repo` is optional: when omitted, the worker runs in dynamic multi-repo mode cloning isolated temporary workspaces per job from validated PostgreSQL `clone_url` rows (with ephemeral `0o700` `GIT_ASKPASS` credentials). With `--dry-run`, prints env-driven topology JSON (`config_backend: "postgresql"`) without connecting to PostgreSQL or Temporal. In live mode, seeds first-boot defaults idempotently and waits gracefully when `setup_completed=false` (or enabled repos/providers are empty) instead of crash-looping. Fails closed on missing `eidos-factory-worker`, invalid `--index-service-url`, invalid holdout or Kubernetes runner settings, or missing database DSN.

### `eidos-factory db-upgrade [--revision REV] [--database-url-env ENV] [--sql]`
Applies Alembic PostgreSQL schema migrations up to `--revision` (default: `head`) over `postgresql+psycopg://` (Psycopg v3) and idempotently seeds first-boot defaults (`factory_settings`, `goose`/`opencode` harnesses, starter agent profiles, and default allocation rules) when connecting to `head`. Emits offline PostgreSQL DDL SQL without connecting when `--sql` is passed, and redacts raw/normalized DSNs and passwords from error output.
