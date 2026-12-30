#!/bin/sh
set -eu

if [ "$#" -lt 1 ] || [ -z "$1" ]; then
  echo "Usage: $0 <migration-message>" >&2
  exit 2
fi

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
REPO_ROOT="$(CDPATH='' cd -- "${SCRIPT_DIR}/../../.." && pwd)"
cd "$REPO_ROOT"

exec uv run alembic -c apps/worker-indexer/alembic/alembic.ini revision --autogenerate -m "$1"
