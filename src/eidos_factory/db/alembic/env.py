"""Alembic environment supporting offline PostgreSQL DDL emission and online Psycopg v3 execution."""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlmodel import SQLModel

import eidos_factory.db.models  # noqa: F401
from eidos_factory.db.migrate import create_postgres_engine, normalize_psycopg_url

config = context.config
target_metadata = SQLModel.metadata


def _resolve_database_url() -> str:
    raw = (
        config.attributes.get("database_url")
        or os.environ.get("DATABASE_URL")
        or config.get_main_option("sqlalchemy.url")
        or ""
    )
    return normalize_psycopg_url(raw)


def run_migrations_offline() -> None:
    """Emit PostgreSQL SQL DDL without opening a database connection."""
    url = config.attributes.get("database_url") or os.environ.get("DATABASE_URL")
    context.configure(
        url=normalize_psycopg_url(url) if url else None,
        target_metadata=target_metadata,
        dialect_name="postgresql",
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations() -> None:
    connectable = create_postgres_engine(_resolve_database_url(), poolclass=pool.NullPool)
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(_do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations against a live PostgreSQL instance via Psycopg v3."""
    asyncio.run(_run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
