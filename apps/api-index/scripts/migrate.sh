#!/bin/sh
set -eu

MAX_ATTEMPTS="${MIGRATE_MAX_ATTEMPTS:-30}"
RETRY_DELAY="${MIGRATE_RETRY_DELAY_SECONDS:-2}"

attempt=0
until python -m api_index.db.migrate; do
    attempt=$((attempt + 1))
    if [ "${attempt}" -ge "${MAX_ATTEMPTS}" ]; then
        echo "python -m api_index.db.migrate failed after ${attempt} attempts" >&2
        exit 1
    fi
    echo "Waiting for PostgreSQL before api-index migration retry (${attempt}/${MAX_ATTEMPTS})..." >&2
    sleep "${RETRY_DELAY}"
done

if [ "${STORAGE_BACKEND:-s3}" = "s3" ] && [ -n "${S3_ENDPOINT_URL:-}" ]; then
    attempt=0
    until python -c '
import asyncio
from factory_core.storage import create_snapshot_store_from_env

async def main() -> None:
    store = create_snapshot_store_from_env()
    try:
        await store.ensure_bucket()
    finally:
        await store.aclose()

asyncio.run(main())
'; do
        attempt=$((attempt + 1))
        if [ "${attempt}" -ge "${MAX_ATTEMPTS}" ]; then
            echo "S3 ensure_bucket failed after ${attempt} attempts" >&2
            exit 1
        fi
        echo "Waiting for S3/RustFS before retry (${attempt}/${MAX_ATTEMPTS})..." >&2
        sleep "${RETRY_DELAY}"
    done
fi
