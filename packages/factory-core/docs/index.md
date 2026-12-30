# `factory-core`

Lean shared Python library providing S3/RustFS object storage, SSRF and secret-env security guards, Prometheus/JSON observability, and the optional table-free PostgreSQL 18 DB helper substrate (`packages/factory-core/`).

Distribution name: `eidos-factory-core` · Optional extra: `eidos-factory-core[db]` · Import root: `factory_core` · Source docs: `packages/factory-core/docs/`

## Diátaxis documentation

- **[How-to guides](how-to/index.md)** — configure `SnapshotStore`, use the table-free `factory_core.db` engine and Alembic helpers in a service, and run unit/live-DB tests.
- **[Reference](reference/index.md)** — subpackages (`storage`, `security`, `observability`, and optional table-free `db`), public exports, and invariant bindings.
- **[Explanation](explanation/index.md)** — why `factory-core` splits database dependencies into `[db]` and keeps all tables, ORM models, and Alembic migrations inside each owning service.
