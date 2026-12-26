# Configuration (PostgreSQL 18)

`eidos-factory` stores all runtime configuration in **PostgreSQL 18** as the single source of truth — there is no checked-in `factory.yaml`, `workers/`, or `runners/` file tree.

## Bootstrap Environment Variables

Services boot solely from infrastructure environment variables:

| Variable | Purpose |
| :--- | :--- |
| `DATABASE_URL` | PostgreSQL 18 DSN (`postgresql://...` normalized to `postgresql+psycopg://`). Never passed to `index-service`. |
| `TEMPORAL_ADDRESS` | Temporal gRPC address (default `localhost:7233`; unused in `index_only` mode). |
| `TEMPORAL_NAMESPACE` | Temporal namespace (default `default`; unused in `index_only` mode). |
| `FACTORY_DEPLOYMENT_MODE` | Optional `full` (default) or `index_only` mode for `serve-console-api` (equivalent to `--mode index-only`). |
| `FACTORY_API_TOKEN` | Static administrative Bearer token protecting `/v1/*` APIs across `intake`, `console-api`, and `index-service` admin/rebuild routes. |
| `INDEX_READ_TOKEN` | Dedicated read-only Bearer token for `index-service` snapshot downloads, repo listing, context, blast-radius, and `POST /v1/embed` (rejected `403` on `/rebuild` and `/v1/admin/config`). |
| `INDEX_SERVICE_URL` | Internal HTTP base URL of `index-service` (e.g., `http://index-service:8081`) used by `console-api`, `intake`, and `worker`. |
| `EIDOS_SEMANTIC_MODEL_DIR` | Directory storing Harrier ONNX weights inside `index-service` (default `/models`). |
| `CONSOLE_SESSION_SECRET` | Cookie signing secret for the React Router Operator Console BFF. |
| `FACTORY_ALLOWED_SECRET_ENVS` | Optional comma-separated allowlist of env-var names selectable in Setup/Provider/Repo/MCP APIs. |
| `FACTORY_MAX_CONCURRENCY_CEILING` | Optional cluster-wide integer cap (`1..5000`) bounding UI edits to provider and agent `max_concurrent_runs`. |

Raw API keys, forge tokens, and MCP auth tokens **never** enter PostgreSQL or HTTP responses — database rows store uppercase POSIX environment variable names only.

## First-Boot Seeding & Setup Wizard

Running `eidos-factory db-upgrade` (or starting `serve-intake`, `serve-console-api`, or `serve-worker`) idempotently seeds:

- Singleton `factory_settings` (`setup_completed=false`, `deployment_mode='full'` or `'index_only'`, `remote_index_config`, default `protected_paths`, `spec_approval`, `merge_policy`, `allowed_egress_hosts`).
- `harness_configs` for `goose` (Apache-2.0) and `opencode` (MIT).
- Starter `agent_profiles` (`default-triage`, `default-researcher`, `default-planner`, `default-builder`, `default-reviewer`) with embedded starter prompts migrated from the former role templates.
- Default `allocation_rules` mapping each stage to its starter agent profile.

Complete initial onboarding via `POST /v1/setup/complete` (or the Operator Console Setup Wizard), choosing either **Full Software Factory** (first repository, provider/env-var name, and default model) or **Remote Index Only** (first repository only; zero LLM provider or model required).

## Out-of-Repo Holdout Verification

Optional holdout suites are configured inside `factory_settings.holdout` (strictly validated by `HoldoutSuiteConfig` with `extra="forbid"`, excluding `allow_unsafe_host_exec`) or via `serve-worker --holdout-dir/--holdout-command/--holdout-timeout`. Holdout execution fails closed under `--runner k8s` and rejects directories inside the target repository.

For validation helpers, see [`packages/factory-core/src/factory_core/config/schema.py`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/config/schema.py) and [`packages/factory-core/src/factory_core/contracts/mcp.py`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/contracts/mcp.py).
