# `worker-indexer` How-to guides

## Run the indexing worker

Copy `apps/worker-indexer/config/.env.example` as a starting point, apply PostgreSQL 18 migrations for `worker-indexer` (`./apps/worker-indexer/scripts/migrate.sh`, `uv run python -m worker_indexer.db.migrate`, or `uv run alembic -c apps/worker-indexer/alembic/alembic.ini upgrade head`), and configure `DATABASE_URL` plus object storage (`STORAGE_BACKEND=s3` for RustFS/S3 or `filesystem` for local testing):

```bash
export DATABASE_URL="postgresql://eidos:password@127.0.0.1:5432/eidos_factory"
export STORAGE_BACKEND="s3"
export S3_ENDPOINT_URL="http://127.0.0.1:9000"
export S3_BUCKET="eidos-snapshots"
export S3_ACCESS_KEY_ID="rustfsadmin"
export S3_SECRET_ACCESS_KEY="change-me"
export S3_FORCE_PATH_STYLE="true"
export INDEXER_WORK_DIR="/work"
export EMBED_SERVICE_URL="http://svc-embed:8082"
export EMBED_INTERNAL_TOKEN="change-me-internal-token"
export ALLOWED_SECRET_ENVS="GITHUB_TOKEN,GITLAB_TOKEN"

uv run python -m worker_indexer --host 0.0.0.0 --port 8083
```

## Autogenerate a schema migration

Edit `apps/worker-indexer/src/worker_indexer/db/models.py` (`WORKER_INDEXER_METADATA`) and generate an Alembic Python migration against PostgreSQL 18:

```bash
./apps/worker-indexer/scripts/makemigrations.sh "describe schema change"
```

## Tune concurrency, mirror disk budget, and polling

- Set `INDEXER_MAX_CONCURRENCY` (default `2`) to control simultaneous repository builds per replica.
- Set `INDEXER_MAX_MIRROR_DISK_MB` (default `4096`) to bound shallow bare Git mirrors under `${INDEXER_WORK_DIR}/mirrors/`.
- Set `INDEXER_POLLER_ENABLED=true` and `INDEXER_POLL_CONCURRENCY=8` to run bounded parallel `git ls-remote` polling under PostgreSQL leader election (`POLLER_LEADER_LOCK_KEY`).
- Set `INDEXER_ORPHAN_GC_INTERVAL_SECONDS` (default `3600`) and `INDEXER_ORPHAN_MIN_AGE_SECONDS` (floor `max(3600, 2 * INDEXER_LEASE_SECONDS)`) to periodically remove unreferenced grace-aged objects under `snapshots/` and `portals/` under dedicated `ORPHAN_GC_LEADER_LOCK_KEY`.

## Run the test suite

```bash
uv run pytest apps/worker-indexer/tests \
  --cov=apps/worker-indexer/src/worker_indexer \
  --cov-report=term-missing
```
