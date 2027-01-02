"""Alembic migration environment for worker-indexer (isolated version_table=alembic_version_worker_indexer)."""

from __future__ import annotations

from factory_core.db.alembic_helpers import run_alembic_env
from worker_indexer.db.models import WORKER_INDEXER_METADATA

run_alembic_env(
    target_metadata=WORKER_INDEXER_METADATA,
    default_version_table="alembic_version_worker_indexer",
    exclude_tables=frozenset(
        {
            "server_settings",
            "forge_credentials",
            "repos",
            "discovery_sources",
            "api_tokens",
            "api_token_repos",
            "audit_events",
            "alembic_version_api_index",
        }
    ),
)
