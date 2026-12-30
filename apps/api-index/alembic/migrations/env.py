"""Alembic migration environment for api-index (isolated alembic_version_api_index table)."""

from __future__ import annotations

from api_index.db.models import API_INDEX_METADATA
from factory_core.db.alembic_helpers import run_alembic_env

EXCLUDE_TABLES: frozenset[str] = frozenset(
    {
        "snapshots",
        "index_jobs",
        "repo_poll_state",
        "alembic_version_worker_indexer",
    }
)

run_alembic_env(
    target_metadata=API_INDEX_METADATA,
    default_version_table="alembic_version_api_index",
    exclude_tables=EXCLUDE_TABLES,
)
