# How-to guides (`api-index`)

## Run `api-index` locally

1. Apply `api-index` PostgreSQL 18 migrations (`alembic_version_api_index`) and seed singleton `server_settings`:

```bash
export DATABASE_URL="postgresql://factory:factory@127.0.0.1:5432/eidos_factory"
uv run python -m api_index.db.migrate
# Or run the container retry helper (also creates the S3/RustFS bucket when STORAGE_BACKEND=s3):
./apps/api-index/scripts/migrate.sh
# Inspect offline PostgreSQL DDL via Alembic directly:
uv run alembic -c apps/api-index/alembic/alembic.ini upgrade head --sql
# Autogenerate a new revision after editing apps/api-index/src/api_index/db/models.py:
./apps/api-index/scripts/makemigrations.sh "describe schema change"
```

2. Copy `apps/api-index/config/.env.example` or export storage, bootstrap admin token, and optional `svc-embed` upstream settings:

```bash
export STORAGE_BACKEND="s3"
export S3_ENDPOINT_URL="http://127.0.0.1:9000"
export S3_BUCKET="eidos-snapshots"
export S3_ACCESS_KEY_ID="rustfsadmin"
export S3_SECRET_ACCESS_KEY="rustfsadmin"
export S3_FORCE_PATH_STYLE="true"
export ADMIN_API_TOKEN="change-me-admin-token"
export EMBED_SERVICE_URL="http://127.0.0.1:8082"
export EMBED_INTERNAL_TOKEN="change-me-internal-embed-token"
export EMBED_PROXY_TIMEOUT_SECONDS="35"
```

3. Start the server via the module entrypoint:

```bash
uv run python -m api_index --host 127.0.0.1 --port 8081
```

## Enable 302 presigned S3/RustFS redirects

1. Set `S3_PUBLIC_ENDPOINT_URL` to the browser/developer-reachable S3/RustFS endpoint when internal cluster DNS differs from external client URLs.
2. Enable `presigned_redirect_enabled: true` via `PUT /v1/admin/settings` (or in `web-console` under `/settings`).
3. Clients sending `If-None-Match` still receive HTTP `304 Not Modified` before any `302` presigned redirect URL is generated.

## Run quality checks and tests

```bash
uv run ruff check apps/api-index
uv run ruff format --check apps/api-index
uv run ty check apps/api-index
uv run pytest apps/api-index/tests --cov=apps/api-index/src/api_index --cov-report=term-missing
```
