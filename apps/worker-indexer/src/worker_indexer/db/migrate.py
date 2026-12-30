"""Alembic PostgreSQL 18 migration runner for worker-indexer (`python -m worker_indexer.db.migrate`)."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from factory_core.db.alembic_helpers import (
    run_downgrade as _run_downgrade,
)
from factory_core.db.alembic_helpers import (
    run_migration_cli,
)
from factory_core.db.alembic_helpers import (
    run_upgrade as _run_upgrade,
)

VERSION_TABLE = "alembic_version_worker_indexer"


def resolve_alembic_ini() -> Path:
    """Resolve apps/worker-indexer/alembic/alembic.ini across editable workspace and Docker /app layouts."""
    override = os.environ.get("WORKER_INDEXER_ALEMBIC_INI", "").strip()
    if override:
        return Path(override)

    candidates = (
        Path(__file__).resolve().parents[3] / "alembic" / "alembic.ini",
        Path("/app/apps/worker-indexer/alembic/alembic.ini"),
        Path.cwd() / "apps" / "worker-indexer" / "alembic" / "alembic.ini",
        Path.cwd() / "alembic" / "alembic.ini",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


ALEMBIC_INI_PATH: Path = resolve_alembic_ini()


def run_upgrade(
    revision: str = "head",
    *,
    database_url: str | None = None,
    sql: bool = False,
    alembic_ini: Path | None = None,
) -> None:
    """Apply worker-indexer Alembic migrations up to ``revision`` (or emit offline SQL when ``sql=True``)."""
    _run_upgrade(
        alembic_ini or resolve_alembic_ini(),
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
    alembic_ini: Path | None = None,
) -> None:
    """Revert worker-indexer Alembic migrations down to ``revision`` (or emit offline SQL when ``sql=True``)."""
    _run_downgrade(
        alembic_ini or resolve_alembic_ini(),
        revision=revision,
        database_url=database_url,
        sql=sql,
        version_table=VERSION_TABLE,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `python -m worker_indexer.db.migrate`."""
    return run_migration_cli(
        resolve_alembic_ini(),
        service_name="worker_indexer.db.migrate",
        version_table=VERSION_TABLE,
        argv=argv,
    )


__all__ = [
    "ALEMBIC_INI_PATH",
    "VERSION_TABLE",
    "main",
    "resolve_alembic_ini",
    "run_downgrade",
    "run_upgrade",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
