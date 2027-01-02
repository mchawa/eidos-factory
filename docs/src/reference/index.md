# Reference

Authoritative lookup documentation for `eidos-factory`:

- **[Configuration & Environment Variables](configuration.md)** — canonical environment variables per service (`api-index`, `svc-embed`, `worker-indexer`, `web-console`, PostgreSQL 18, RustFS/S3) and singleton `server_settings`.
- **[Data Model (PostgreSQL 18)](data-model.md)** — per-service Alembic ownership (`apps/api-index/alembic/` 7 tables + `apps/worker-indexer/alembic/` 3 tables = 10 tables total, isolated version tables, zero cross-service FKs) and fenced job queue transitions.
- **[Entrypoints & HTTP APIs](entrypoints-and-api.md)** — Python module entrypoints (`python -m <service>`, `python -m api_index.db.migrate`, `python -m worker_indexer.db.migrate`), `api-index` endpoints (`CTR-API-INDEX`), `svc-embed` internal API (`CTR-SVC-EMBED`), and `worker-indexer` ops server.
