"""Service-owned SQLModel tables, server_settings seeding, and Alembic migration entrypoint for api-index."""

from __future__ import annotations

from typing import Any

from api_index.db.models import (
    API_INDEX_METADATA,
    ApiIndexSQLModel,
    ApiToken,
    ApiTokenRepo,
    AuditEvent,
    DiscoverySource,
    ForgeCredential,
    Repo,
    ServerSettings,
    index_jobs_table,
    repo_poll_state_table,
    snapshots_table,
)
from api_index.db.seed import (
    seed_server_defaults,
    seed_server_defaults_for_engine,
    seed_server_defaults_in_session,
)

_MIGRATE_EXPORTS: frozenset[str] = frozenset(
    {
        "ALEMBIC_INI_PATH",
        "VERSION_TABLE",
        "resolve_alembic_ini_path",
        "run_downgrade",
        "run_upgrade",
    }
)


def __getattr__(name: str) -> Any:
    # Lazily expose migrate symbols so `python -W error -m api_index.db.migrate` avoids runpy sys.modules warnings.
    if name in _MIGRATE_EXPORTS:
        from api_index.db import migrate as _migrate

        return getattr(_migrate, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ALEMBIC_INI_PATH",
    "API_INDEX_METADATA",
    "VERSION_TABLE",
    "ApiIndexSQLModel",
    "ApiToken",
    "ApiTokenRepo",
    "AuditEvent",
    "DiscoverySource",
    "ForgeCredential",
    "Repo",
    "ServerSettings",
    "index_jobs_table",
    "repo_poll_state_table",
    "resolve_alembic_ini_path",
    "run_downgrade",
    "run_upgrade",
    "seed_server_defaults",
    "seed_server_defaults_for_engine",
    "seed_server_defaults_in_session",
    "snapshots_table",
]
