"""Service-owned Alembic migration runner (`python -m api_index.db.migrate`) for api-index."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from api_index.db.seed import seed_server_defaults_for_engine
from factory_core.db.alembic_helpers import (
    run_downgrade as _core_run_downgrade,
)
from factory_core.db.alembic_helpers import (
    run_migration_cli,
)
from factory_core.db.alembic_helpers import (
    run_upgrade as _core_run_upgrade,
)

VERSION_TABLE = "alembic_version_api_index"


def resolve_alembic_ini_path() -> Path:
    """Locate apps/api-index/alembic/alembic.ini in editable workspaces, Docker (/app), or custom env overrides."""
    override = os.environ.get("API_INDEX_ALEMBIC_INI", "").strip()
    if override:
        return Path(override)
    candidates = (
        Path(__file__).resolve().parents[3] / "alembic" / "alembic.ini",
        Path.cwd() / "apps" / "api-index" / "alembic" / "alembic.ini",
        Path.cwd() / "alembic" / "alembic.ini",
        Path("/app/apps/api-index/alembic/alembic.ini"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


ALEMBIC_INI_PATH = resolve_alembic_ini_path()


def run_upgrade(
    revision: str = "head",
    *,
    database_url: str | None = None,
    sql: bool = False,
) -> None:
    """Apply api-index Alembic migrations (version_table=alembic_version_api_index)."""
    _core_run_upgrade(
        resolve_alembic_ini_path(),
        revision=revision,
        database_url=database_url,
        sql=sql,
        version_table=VERSION_TABLE,
    )


def run_downgrade(
    revision: str = "base",
    *,
    database_url: str | None = None,
    sql: bool = False,
) -> None:
    """Revert api-index Alembic migrations (version_table=alembic_version_api_index)."""
    _core_run_downgrade(
        resolve_alembic_ini_path(),
        revision=revision,
        database_url=database_url,
        sql=sql,
        version_table=VERSION_TABLE,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `python -m api_index.db.migrate`."""

    async def _seed_post_upgrade(engine: object) -> None:
        from sqlalchemy.ext.asyncio import AsyncEngine

        assert isinstance(engine, AsyncEngine)
        await seed_server_defaults_for_engine(engine)

    return run_migration_cli(
        resolve_alembic_ini_path(),
        service_name="api_index.db.migrate",
        version_table=VERSION_TABLE,
        post_upgrade_fn=_seed_post_upgrade,
        argv=argv,
    )


__all__ = [
    "ALEMBIC_INI_PATH",
    "VERSION_TABLE",
    "main",
    "resolve_alembic_ini_path",
    "run_downgrade",
    "run_upgrade",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
