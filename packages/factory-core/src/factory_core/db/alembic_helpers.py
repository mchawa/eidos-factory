"""Generic, table-free Alembic migration and DSN secret-redaction helpers shared across DB services."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from alembic import command, context
from alembic.config import Config
from sqlalchemy import MetaData, pool
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine

from factory_core.db.engine import create_postgres_engine, normalize_psycopg_url

if TYPE_CHECKING:
    from alembic.runtime.environment import IncludeObjectFn, NameFilterType
    from sqlalchemy.sql.schema import SchemaItem

_SENSITIVE_DSN_QUERY_KEYS: frozenset[str] = frozenset({"password", "sslpassword"})


def _add_secret_variants(candidates: list[str], value: str | None) -> None:
    if not value:
        return
    for variant in (value, unquote(value), quote(value, safe="")):
        if variant and len(variant) >= 2:
            candidates.append(variant)


def redact_dsn_secrets(message: str, raw_dsn: str) -> str:
    """Scrub full DSN, normalized DSN, userinfo/make_url password fragments, and query password values from errors."""
    if not raw_dsn:
        return message
    candidates: list[str] = [raw_dsn]
    try:
        normalized = normalize_psycopg_url(raw_dsn)
        if normalized:
            candidates.append(normalized)
    except ValueError:
        pass
    try:
        parsed = urlsplit(raw_dsn)
        _add_secret_variants(candidates, parsed.password)
        if parsed.netloc.count("@") > 1:
            userinfo, _host = parsed.netloc.rsplit("@", 1)
            if ":" in userinfo:
                _, raw_pw = userinfo.split(":", 1)
                _add_secret_variants(candidates, raw_pw)
                for fragment in raw_pw.split("@"):
                    _add_secret_variants(candidates, fragment)
        for key, val in parse_qsl(parsed.query, keep_blank_values=True):
            if key.strip().lower() in _SENSITIVE_DSN_QUERY_KEYS:
                _add_secret_variants(candidates, val)
    except ValueError:
        pass
    try:
        sa_url = make_url(raw_dsn)
        _add_secret_variants(candidates, sa_url.password)
        if "@" in (sa_url.host or ""):
            candidates.append(str(sa_url.host))
            for fragment in str(sa_url.host).split("@")[:-1]:
                _add_secret_variants(candidates, fragment)
        for key, val in sa_url.query.items():
            if key.strip().lower() in _SENSITIVE_DSN_QUERY_KEYS:
                if isinstance(val, str):
                    _add_secret_variants(candidates, val)
                else:
                    for item in val:
                        _add_secret_variants(candidates, item)
    except (ArgumentError, ValueError):
        pass
    out = message
    for secret in sorted(set(candidates), key=len, reverse=True):
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def build_alembic_config(
    alembic_ini: Path,
    database_url: str | None = None,
    *,
    version_table: str | None = None,
) -> Config:
    """Build an Alembic Config from a service's alembic.ini without passing DATABASE_URL through configparser ``%``."""
    resolved = alembic_ini.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Alembic config file not found: '{alembic_ini}'.")
    cfg = Config(str(resolved))
    if database_url is not None:
        cfg.attributes["database_url"] = normalize_psycopg_url(database_url)
    if version_table is not None:
        cfg.attributes["version_table"] = version_table
    return cfg


def run_upgrade(
    alembic_ini: Path,
    *,
    revision: str = "head",
    database_url: str | None = None,
    sql: bool = False,
    version_table: str | None = None,
) -> None:
    """Apply a service's Alembic migrations up to ``revision`` (or emit offline PostgreSQL SQL when ``sql=True``)."""
    cfg = build_alembic_config(alembic_ini, database_url=database_url, version_table=version_table)
    command.upgrade(cfg, revision, sql=sql)


def run_downgrade(
    alembic_ini: Path,
    *,
    revision: str = "base",
    database_url: str | None = None,
    sql: bool = False,
    version_table: str | None = None,
) -> None:
    """Revert a service's Alembic migrations down to ``revision`` (or emit offline PostgreSQL SQL when ``sql=True``)."""
    cfg = build_alembic_config(alembic_ini, database_url=database_url, version_table=version_table)
    command.downgrade(cfg, revision, sql=sql)


def _make_include_object(exclude_tables: frozenset[str]) -> IncludeObjectFn:
    """Build an Alembic include_object filter that skips sibling-service tables and their owned indexes/constraints."""
    excluded = frozenset(exclude_tables)

    def _include_object(
        obj: SchemaItem,
        name: str | None,
        type_: NameFilterType,
        _reflected: bool,
        compare_to: SchemaItem | None,
    ) -> bool:
        if not excluded:
            return True
        if type_ == "table":
            table_name = name if name is not None else getattr(obj, "name", None)
            return table_name not in excluded and getattr(obj, "name", None) not in excluded
        owner_table = getattr(obj, "table", None)
        if getattr(owner_table, "name", None) in excluded:
            return False
        compare_table = getattr(compare_to, "table", None)
        return getattr(compare_table, "name", None) not in excluded

    return _include_object


def run_alembic_env(
    *,
    target_metadata: MetaData,
    default_version_table: str,
    exclude_tables: frozenset[str] = frozenset(),
) -> None:
    """Execute standard offline/online Psycopg v3 Alembic env setup with an isolated ``version_table`` and table filter."""
    cfg = context.config
    version_table = str(
        cfg.attributes.get("version_table") or cfg.get_main_option("version_table") or default_version_table
    )
    include_object = _make_include_object(exclude_tables)

    if context.is_offline_mode():
        url = cfg.attributes.get("database_url")
        context.configure(
            url=normalize_psycopg_url(url) if url else None,
            target_metadata=target_metadata,
            version_table=version_table,
            include_object=include_object,
            compare_type=True,
            compare_server_default=True,
            dialect_name="postgresql",
            literal_binds=True,
            dialect_opts={"paramstyle": "named"},
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    raw_url = (
        cfg.attributes.get("database_url")
        or os.environ.get("DATABASE_URL")
        or cfg.get_main_option("sqlalchemy.url")
        or ""
    )
    dsn = normalize_psycopg_url(raw_url)

    def _do_run(connection: Connection) -> None:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table=version_table,
            include_object=include_object,
            compare_type=True,
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()

    async def _run_async() -> None:
        connectable = create_postgres_engine(dsn, poolclass=pool.NullPool)
        try:
            async with connectable.connect() as connection:
                await connection.run_sync(_do_run)
        finally:
            await connectable.dispose()

    asyncio.run(_run_async())


def run_migration_cli(
    alembic_ini: Path,
    *,
    service_name: str,
    version_table: str,
    post_upgrade_fn: Callable[[AsyncEngine], Awaitable[None]] | None = None,
    argv: Sequence[str] | None = None,
) -> int:
    """Run a service's PostgreSQL 18 migrations via stdlib argparse with DSN secret redaction."""
    parser = argparse.ArgumentParser(
        prog=f"python -m {service_name}",
        description=f"Apply Alembic PostgreSQL 18 migrations for {service_name} (version_table={version_table}).",
    )
    parser.add_argument("--revision", default="head", help="Target Alembic revision (default: head).")
    parser.add_argument(
        "--database-url-env",
        default="DATABASE_URL",
        help="Environment variable holding the PostgreSQL DSN (default: DATABASE_URL).",
    )
    parser.add_argument(
        "--sql",
        action="store_true",
        help="Emit offline PostgreSQL DDL SQL to stdout without connecting to a database.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    database_url: str | None = None
    if not args.sql:
        database_url = os.environ.get(args.database_url_env, "").strip()
        if not database_url:
            print(f"Error: Required database DSN env var '{args.database_url_env}' is not set.", file=sys.stderr)
            return 1
    try:
        run_upgrade(
            alembic_ini,
            revision=args.revision,
            database_url=database_url,
            sql=args.sql,
            version_table=version_table,
        )
        if not args.sql and database_url is not None and args.revision == "head" and post_upgrade_fn is not None:

            async def _post() -> None:
                engine = create_postgres_engine(database_url)
                try:
                    await post_upgrade_fn(engine)
                finally:
                    await engine.dispose()

            asyncio.run(_post())
    except Exception as exc:
        candidate = database_url or os.environ.get(args.database_url_env, "").strip()
        detail = redact_dsn_secrets(str(exc), candidate)
        print(f"Error: Migration failed for {service_name}: {detail}", file=sys.stderr)
        return 1
    return 0


__all__ = [
    "build_alembic_config",
    "redact_dsn_secrets",
    "run_alembic_env",
    "run_downgrade",
    "run_migration_cli",
    "run_upgrade",
]
