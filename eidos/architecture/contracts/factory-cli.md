---
type: tech/contract
id: CTR-FACTORY-CLI
title: "Eidos Factory CLI Contract"
status: active
version: "0.15.0"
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

### `eidos-factory serve-intake [--host HOST] [--port PORT] [--api-token-env ENV] [--database-url-env ENV] [--reviewer-provider NAME] [--index-service-url URL]`
Starts the PostgreSQL-driven Starlette ticket submission API (`POST /v1/tickets`, supporting optional `provider`/`model` auto-resolution, `domain_tag`, `labels`, and `agent_overrides`, enforcing the shared PostgreSQL circuit breaker and returning `503` while `setup_completed=false`) and dynamic GitHub/GitLab webhook HTTP server (`POST /webhooks/github`, `POST /webhooks/gitlab`). When `--index-service-url` (or `INDEX_SERVICE_URL`) is configured, verified default-branch GitHub `push` and GitLab `Push Hook` events dispatch idempotent fail-open `POST /v1/repos/{repo_id}/index-snapshot/rebuild` requests using `FACTORY_API_TOKEN`. Seeds first-boot defaults idempotently and fails closed if `eidos-factory-intake` is missing or required token, database DSN, or `--index-service-url` settings are invalid/unset.

### `eidos-factory serve-console-api [--host HOST] [--port PORT] [--mode full|index-only] [--api-token-env ENV] [--database-url-env ENV] [--index-service-url URL] [--repo PATH]`
Starts the dedicated Bearer-authenticated Control-Plane Operator Console API (`CNT-FACTORY-CONSOLE-API`, default port `8082`) serving PostgreSQL-backed Setup Wizard, settings, secret allowlist metadata, repositories, providers, harnesses, HTTP-only MCPs, versioned agent profiles with revision rollback and utilization, priority allocation rules, remote index management (`/v1/remote-index*`), read aggregations, multi-replica PostgreSQL `LISTEN/NOTIFY`-bridged SSE (`/v1/events/stream`), blast-radius previews, and audited mutating lifecycle controls. In `--mode index-only` (or `FACTORY_DEPLOYMENT_MODE=index_only`), boots cleanly without connecting to Temporal using `IndexOnlyConsoleController` and wires `HttpIndexAdminClient` against `--index-service-url` (`INDEX_SERVICE_URL`) for sanitized `PUT /v1/admin/config` synchronization. Boots cleanly when `setup_completed=false`, seeds defaults idempotently, and fails closed if `eidos-factory-console-api` is missing or required token/DSN env vars are unset.

### `eidos-factory serve-index [--repo PATH] [--repos-config PATH] [--repo-id N] [--repo-slug SLUG] [--repo-clone-url URL] [--default-branch BRANCH] [--forge github|gitlab|bare_git] [--git-token-env ENV] [--webhook-secret-env ENV] [--snapshot-dir PATH] [--enable-embeddings/--no-enable-embeddings] [--model-dir PATH] [--history-depth N] [--max-snapshots N] [--max-rebuild-queue N] [--poll-interval-seconds N] [--host HOST] [--port PORT] [--eidos-binary BIN] [--api-token-env ENV] [--read-token-env ENV]`
Starts the DB-free multi-repository Eidos index snapshot, warm Harrier ONNX embedding, direct GitHub/GitLab push webhook, admin config sync, and read-only context/blast-radius HTTP service (`CTR-FACTORY-INDEX-API`, default port `8081`). Supports UI-managed configuration pushed via `PUT /v1/admin/config` and persisted atomically to `<snapshot_dir>/admin_config.json`, headless `--repos-config` YAML/JSON multi-repo files, or single-repo CLI flags (`--repo` or `--repo-clone-url`), with optional background `git ls-remote` polling (`--poll-interval-seconds`) and split Bearer auth (`--api-token-env` `FACTORY_API_TOKEN` vs read-only `--read-token-env` `INDEX_READ_TOKEN`).

### `eidos-factory build-index-snapshot [--repo PATH] [--repo-id N] [--repo-slug SLUG] [--repo-clone-url URL] [--default-branch BRANCH] [--forge github|gitlab|bare_git] [--git-token-env ENV] [--sha SHA] [--snapshot-dir PATH] [--eidos-binary BIN] [--enable-embeddings/--no-enable-embeddings] [--model-dir PATH] [--history-depth N] [--max-snapshots N] [--json]`
Builds and publishes one verified compressed Eidos SQLite `index.db` snapshot (`zstd` + `gzip`, uncompressed + wire SHA-256 digests, optional Harrier ONNX embeddings via `--enable-embeddings` and `--model-dir`) from a local `--repo` or remote `--repo-clone-url` for CLI or CI usage, printing the resulting `SnapshotManifest` as a Rich table or JSON (`--json`).

### `eidos-factory metrics --input PATH [--current-concurrency N] [--min-samples N] [--min-merge-rate FLOAT] [--fail-on-rollback] [--json]`
Evaluates Phase 4 readiness metrics and the concurrency ramp ladder (`5 -> 25 -> 100 -> 500 -> 1000`) from a JSON array of `TicketMetricSample` objects. Exits `0` on valid evaluation (`2` when `--fail-on-rollback` is set and decision action is `rollback`, `1` on missing or invalid input).

### `eidos-factory serve-worker [--repo PATH] [--database-url-env ENV] [--artifact-backend postgres|filesystem] [--artifact-dir PATH] [--max-control-activities N] [--reviewer-provider NAME] [--reviewer-model ID] [--runner local-docker|k8s] [--k8s-namespace NS] [--k8s-runtime-class CLASS] [--k8s-worker-secret SECRET] [--k8s-repo-clone-url URL] [--holdout-dir PATH] [--holdout-command CMD] [--holdout-timeout N] [--index-service-url URL] [--api-token-env ENV] [--index-read-token-env ENV] [--k8s-index-read-secret SECRET] [--dry-run]`
Starts Temporal control-plane and per-provider workers configured purely from environment variables and PostgreSQL 18. `--repo` is optional: when omitted, the worker runs in dynamic multi-repo mode cloning isolated temporary workspaces per job from validated PostgreSQL `clone_url` rows (with ephemeral `0o700` `GIT_ASKPASS` credentials). Supports optional sandbox read-only snapshot seeding and remote embedding wiring via `--index-service-url`, `--index-read-token-env` (rejecting `FACTORY_API_TOKEN`), and `--k8s-index-read-secret` (dedicated non-control Kubernetes Secret). With `--dry-run`, prints env-driven topology JSON (`config_backend: "postgresql"`) without connecting to PostgreSQL or Temporal. In live mode, seeds first-boot defaults idempotently and waits gracefully when `setup_completed=false` (or enabled repos/providers are empty) instead of crash-looping. Fails closed on missing `eidos-factory-worker`, invalid `--index-service-url`, invalid holdout or Kubernetes runner settings, or missing database DSN.

### `eidos-factory db-upgrade [--revision REV] [--database-url-env ENV] [--sql]`
Applies Alembic PostgreSQL schema migrations up to `--revision` (default: `head`) over `postgresql+psycopg://` (Psycopg v3) and idempotently seeds first-boot defaults (`factory_settings`, `goose`/`opencode` harnesses, starter agent profiles, and default allocation rules) when connecting to `head`. Emits offline PostgreSQL DDL SQL without connecting when `--sql` is passed, and redacts raw/normalized DSNs and passwords from error output.
