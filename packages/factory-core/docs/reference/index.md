# `factory-core` Reference

## Package layout

| Path | Responsibility |
| --- | --- |
| `src/factory_core/adapters/` | Harness CLI adapter (`GooseAdapter`, ACP transport) |
| `src/factory_core/config/` | Pydantic config models, secret allowlists, concurrency ceilings, and YAML 1.2.2 frontmatter loader |
| `src/factory_core/contracts/` | `temporalio`-free workflow DTOs, names, queue helper, and index protocols |
| `src/factory_core/db/` | Alembic migrations, SQLModel tables, Psycopg v3 engine, `PostgresFactoryStateStore` |
| `src/factory_core/forge_broker/` | GitHub/GitLab webhook verification, PR/MR, and commit status brokers |
| `src/factory_core/gatekeeper/` | Spec contract hashing, protected paths, holdout suites |
| `src/factory_core/metrics/` | Scale ramp gate evaluator and `WaveCircuitBreaker` |
| `src/factory_core/runner/` | `LocalDockerRunner` and `KubernetesSandboxRunner` |
| `src/factory_core/scheduler/` | Atomic `LockManager` and `WaveBisectCoordinator` |
| `src/factory_core/cli.py` | Typer CLI entrypoint (`eidos-factory`) |
| `tests/` | Localized unit and live PostgreSQL 18 integration tests |

## Key contracts (`factory_core.contracts`)

- **`workflows.py`** — `SINGLE_PR_WORKFLOW_NAME`, `DELTA_ARCHIVE_WORKFLOW_NAME`, `WAVE_MERGE_WORKFLOW_NAME`, `APPROVE_SPEC_SIGNAL_NAME`, `provider_task_queue`, and immutable workflow/signal dataclasses.
- **`index.py`** — `ContextTier`, `BlastConfidence`, `IndexServiceError`, and `IndexBlastRadiusProtocol`.
