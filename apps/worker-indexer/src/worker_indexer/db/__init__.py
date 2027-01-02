"""Service-owned database models and lazy migration entrypoint for worker-indexer."""

from __future__ import annotations

from typing import Any

from worker_indexer.db.models import (
    API_TOKENS_TABLE,
    AUDIT_EVENTS_TABLE,
    DISCOVERY_SOURCES_TABLE,
    FORGE_CREDENTIALS_TABLE,
    REPOS_TABLE,
    SERVER_SETTINGS_TABLE,
    WORKER_INDEXER_METADATA,
    IndexJob,
    RepoPollState,
    Snapshot,
    WorkerIndexerSQLModel,
)

_MIGRATE_EXPORTS = frozenset(
    {"ALEMBIC_INI_PATH", "VERSION_TABLE", "main", "resolve_alembic_ini", "run_downgrade", "run_upgrade"}
)


def __getattr__(name: str) -> Any:
    """Lazily expose migrate helpers so `python -W error -m worker_indexer.db.migrate` emits zero runpy warnings."""
    if name in _MIGRATE_EXPORTS:
        from worker_indexer.db import migrate

        return getattr(migrate, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "API_TOKENS_TABLE",
    "AUDIT_EVENTS_TABLE",
    "DISCOVERY_SOURCES_TABLE",
    "FORGE_CREDENTIALS_TABLE",
    "REPOS_TABLE",
    "SERVER_SETTINGS_TABLE",
    "WORKER_INDEXER_METADATA",
    "IndexJob",
    "RepoPollState",
    "Snapshot",
    "WorkerIndexerSQLModel",
]
