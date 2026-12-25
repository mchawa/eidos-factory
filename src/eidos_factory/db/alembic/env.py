"""Alembic environment supporting offline PostgreSQL DDL emission and online asyncpg execution."""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from eidos_factory.db.migrate import normalize_asyncpg_url

config = context.config


def _resolve_database_url() -> str:
    raw = (
        config.attributes.get("database_url")
        or os.environ.get("DATABASE_URL")
        or config.get_main_option("sqlalchemy.url")
        or ""
    )
    return normalize_asyncpg_url(raw)


def run_migrations_offline() -> None:
    """Emit PostgreSQL SQL DDL without opening a database connection."""
    url = config.attributes.get("database_url") or os.environ.get("DATABASE_URL")
    context.configure(
        url=normalize_asyncpg_url(url) if url else None,
        dialect_name="postgresql",
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations() -> None:
    connectable = create_async_engine(_resolve_database_url(), poolclass=pool.NullPool)
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(_do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations against a live PostgreSQL instance via asyncpg."""
    asyncio.run(_run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
