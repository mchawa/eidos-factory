# `factory-core` How-to guides

## Run database migrations

Apply all Alembic migrations to PostgreSQL 18:

```bash
export DATABASE_URL="postgresql://eidos:password@127.0.0.1:5432/eidos_factory"
uv run eidos-factory db-upgrade
```

Emit offline DDL without connecting to PostgreSQL:

```bash
uv run eidos-factory db-upgrade --sql
```

## Validate configuration and register a repository

```bash
uv run eidos-factory config validate factory.yaml
uv run eidos-factory register-repo --config factory.yaml
```

## Run the local test suite

```bash
uv run pytest packages/factory-core/tests
```

To include live PostgreSQL 18 tests:

```bash
EIDOS_FACTORY_TEST_DATABASE_URL="postgresql://eidos:password@127.0.0.1:5432/eidos_factory" \
  uv run pytest -m postgres packages/factory-core/tests -v --no-cov
```
