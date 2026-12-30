#!/bin/sh
set -eu

MAX_ATTEMPTS="${MIGRATE_MAX_ATTEMPTS:-30}"
SLEEP_SECONDS="${MIGRATE_RETRY_SLEEP_SECONDS:-2}"
attempt=1

while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do
  if python -m worker_indexer.db.migrate; then
    exit 0
  fi
  if [ "$attempt" -eq "$MAX_ATTEMPTS" ]; then
    echo "worker-indexer migration failed after ${MAX_ATTEMPTS} attempts." >&2
    exit 1
  fi
  echo "worker-indexer migration attempt ${attempt}/${MAX_ATTEMPTS} failed; retrying in ${SLEEP_SECONDS}s..." >&2
  attempt=$((attempt + 1))
  sleep "$SLEEP_SECONDS"
done
