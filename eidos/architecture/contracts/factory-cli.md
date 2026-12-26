---
type: tech/contract
id: CTR-FACTORY-CLI
title: "Eidos Factory CLI Contract"
status: active
version: "0.12.0"
container: CNT-FACTORY-CLI
specification_file: "packages/factory-core/src/factory_core/cli.py"
protocol: cli_args
---
# Contract: Eidos Factory CLI Interface

## Command Specifications

### `eidos-factory --version`
Displays the installed `eidos-factory` version and exits with code `0`.

### `eidos-factory info [--json]`
Displays control-plane metadata (`name`, `version`, `config_schema_version`, `default_harness`, `spec_approval_mode`) as a Rich table or JSON (`--json`).

### `eidos-factory config validate [PATH] [--json]`
Validates `factory.yaml` (default: `./factory.yaml`) against Open Factory Spec v0.1 and `x-eidos` schema rules, exiting `0` when valid and `1` on syntax, duplicate-key, secret-reference, or schema errors.

### `eidos-factory config show [PATH]`
Parses `factory.yaml` (default: `./factory.yaml`) and prints canonical JSON using Open Factory Spec field aliases.

### `eidos-factory run [--prompt TEXT] [--prompt-file PATH] [--repo PATH] [--config PATH] [--provider NAME] [--model ID] [--mode cli|acp] [--base-ref REF] [--image IMAGE] [--artifact-dir PATH] [--read-only] [--dry-run] [--json]`
Runs one task using `GooseAdapter` inside `LocalDockerRunner` over an isolated detached clone, checks emitted `patch.diff` paths against `x-eidos.protected_paths`, and writes `patch.diff`, `stdout.log`, `stderr.log`, and `receipt.json`. With `--dry-run`, prints the sanitized Docker argv and forwarded environment variable names without invoking Docker or cloning. Exits `0` when clean and `1` on invalid input/config, non-zero harness exit, timeout, or protected-path violations.

### `eidos-factory spec-hash <DELTA_PATH> [--verify HASH] [--config PATH] [--json]`
Computes or verifies the canonical SHA-256 Option 1 contract hash for a SpecDelta Markdown file using `x-eidos.specApproval.hashSections` (when `--config` is passed) or the default `mutations`/`expect` sections. Exits `0` on success or matching `--verify` hash, and `1` on missing files, malformed frontmatter, invalid config, or hash mismatch.

### `eidos-factory register-repo [--config PATH] [--database-url-env ENV] [--json]`
Idempotently registers all repositories configured in `factory.yaml` into the PostgreSQL `repos` table (`INSERT ... ON CONFLICT (slug) DO UPDATE`) and prints the registered repository IDs as a Rich table or JSON (`--json`). Fails closed (`exit 1`) on invalid config or missing database DSN.

### `eidos-factory serve-intake [--config PATH] [--host HOST] [--port PORT] [--api-token-env ENV] [--database-url-env ENV] [--reviewer-provider NAME]`
Starts the Starlette ticket submission API (`POST /v1/tickets`, enforcing the shared PostgreSQL circuit breaker) and GitHub/GitLab webhook HTTP server (`POST /webhooks/github`, `POST /webhooks/gitlab`), backed by `PostgresFactoryStateStore` via `StoreApprovalResolver` and registered `repos` lookups (routing PR-closed/merged webhooks to release `delta_locks`), failing closed with friendly package diagnostics if the optional `eidos-factory-intake` package is missing or if `factory.yaml` is invalid, repositories are unregistered in PostgreSQL, `--reviewer-provider` is invalid, or required token, database DSN, or enabled forge webhook secret environment variables are unset or whitespace-only.

### `eidos-factory serve-console-api [--config PATH] [--host HOST] [--port PORT] [--api-token-env ENV] [--database-url-env ENV] [--index-service-url URL] [--repo PATH]`
Starts the dedicated Bearer-authenticated Control-Plane Operator Console API (`CNT-FACTORY-CONSOLE-API`, default port `8082`) serving PostgreSQL read aggregations, multi-replica PostgreSQL `LISTEN/NOTIFY`-bridged Server-Sent Events (`/v1/events/stream`), blast-radius previews (deferring local `ReadOnlyIndexService` import unless `--repo` is provided), and audited mutating lifecycle controls (`approve-spec`, `cancel`, `retry`, `release-locks`, `flags`, `waves/run`, PostgreSQL-persisted circuit breaker `trip`/`reset`, `maintenance/archive`). Fails closed with friendly package diagnostics if `eidos-factory-console-api` is uninstalled or if `factory.yaml` is invalid or required token or database DSN environment variables are unset or whitespace-only.

### `eidos-factory serve-index [--repo PATH] [--host HOST] [--port PORT] [--eidos-binary BIN] [--api-token-env ENV]`
Starts the read-only Eidos context and blast-radius HTTP index service (`GET /healthz`, `POST /v1/context`, `POST /v1/blast-radius`) against a checkout whose `eidos/.cache` directory is writable for SQLite WAL mode, failing closed with friendly package diagnostics if `eidos-factory-index-service` is uninstalled or if the repository directory is missing or the required Bearer token environment variable is unset or whitespace-only.

### `eidos-factory metrics --input PATH [--current-concurrency N] [--min-samples N] [--min-merge-rate FLOAT] [--fail-on-rollback] [--json]`
Evaluates Phase 4 readiness metrics and the concurrency ramp ladder (`5 -> 25 -> 100 -> 500 -> 1000`) from a JSON array of `TicketMetricSample` objects. Exits `0` on valid evaluation (`2` when `--fail-on-rollback` is set and decision action is `rollback`, `1` on missing or invalid input).

### `eidos-factory serve-worker [--config PATH] [--repo PATH] [--database-url-env ENV] [--artifact-backend postgres|filesystem] [--artifact-dir PATH] [--max-control-activities N] [--reviewer-provider NAME] [--reviewer-model ID] [--runner local-docker|k8s] [--k8s-namespace NS] [--k8s-runtime-class CLASS] [--k8s-worker-secret SECRET] [--k8s-repo-clone-url URL] [--holdout-dir PATH] [--holdout-command CMD] [--holdout-timeout N] [--index-service-url URL] [--api-token-env ENV] [--dry-run]`
Starts Temporal control-plane and per-provider workers backed by `FactoryStageExecutor`, `GitWaveMergeDriver`, `PostgresFactoryStateStore`, optional `HttpIndexBlastRadiusClient` (when `--index-service-url` or `INDEX_SERVICE_URL` is configured, requiring `--api-token-env` / `FACTORY_API_TOKEN` for live startup) or local `ReadOnlyIndexService` (when `eidos-factory-index-service` is installed; otherwise warns and locks direct targets only), `PostgresPatchArtifactStore` (default `--artifact-backend postgres`, or `FilesystemPatchArtifactStore` when `filesystem` is selected), and either `LocalDockerSandboxRunner` (`--runner local-docker`) or `KubernetesStageSandboxRunner` (`--runner k8s`). Optional out-of-repo holdout execution is configured via `--holdout-dir` / `--holdout-command` / `--holdout-timeout` (falling back to `x-eidos.holdout` in `factory.yaml`), rejecting directories inside `--repo` and failing closed under `--runner k8s` whenever holdout is enabled because containerized Docker holdout execution is not yet supported as a Kubernetes Job. In `k8s` mode, provider API keys stay isolated inside `--k8s-worker-secret` via single-provider `secretKeyRef` on ephemeral sandbox Pods and are never required in the control-plane worker Pod environment. With `--dry-run`, prints the sanitized task-queue, runner, holdout, and `index_service_url` (when configured) topology JSON without connecting to Temporal, PostgreSQL, Docker, or Kubernetes; otherwise fails closed with friendly package diagnostics if `eidos-factory-worker` is uninstalled or on missing repo, empty providers, `apiKeyEnv` collision with control-plane secrets (including `--api-token-env`), invalid `--index-service-url`, invalid holdout or Kubernetes runner settings (such as control-plane Secret names), invalid `--artifact-backend` / `--reviewer-provider`, missing explicit `--reviewer-model` (when `workerDefaults.model` is unset), unregistered repository in PostgreSQL, database DSN, provider `apiKeyEnv` (in `local-docker` mode), or primary forge token env var.

### `eidos-factory db-upgrade [--revision REV] [--database-url-env ENV] [--sql]`
Applies Alembic PostgreSQL schema migrations up to `--revision` (default: `head`) over `postgresql+psycopg://` (Psycopg v3) using the DSN stored in `--database-url-env` (default: `DATABASE_URL`), or emits offline PostgreSQL DDL SQL without connecting when `--sql` is passed. Exits `0` on success and `1` on missing DSN or migration error (redacting the raw DSN, normalized DSN, and raw/URL-decoded password from error output).
