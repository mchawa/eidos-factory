"""Alembic migration helpers and Psycopg v3 async engine factory."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import orjson
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

DB_DIR = Path(__file__).resolve().parent
ALEMBIC_DIR = DB_DIR / "alembic"
MIGRATIONS_DIR = DB_DIR / "migrations"


def normalize_psycopg_url(url: str) -> str:
    """Normalize a PostgreSQL DSN to SQLAlchemy's postgresql+psycopg:// (Psycopg v3) driver scheme."""
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("DATABASE_URL must not be empty.")
    if "://" not in cleaned:
        raise ValueError("DATABASE_URL must use a postgres://, postgresql://, or postgresql+psycopg:// scheme.")
    scheme, rest = cleaned.split("://", 1)
    scheme_lower = scheme.lower()
    if scheme_lower not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("DATABASE_URL must use a postgres://, postgresql://, or postgresql+psycopg:// scheme.")
    if not rest.strip():
        raise ValueError("DATABASE_URL must include a host or database target.")
    normalized = cleaned if scheme == "postgresql+psycopg" else f"postgresql+psycopg://{rest}"
    try:
        parsed = urlsplit(normalized)
    except ValueError:
        raise ValueError("DATABASE_URL is not a valid PostgreSQL URL.") from None
    if not parsed.hostname and not parsed.path.strip("/"):
        raise ValueError("DATABASE_URL must include a host or database target.")
    return normalized


def _orjson_dumps(value: Any) -> str:
    return orjson.dumps(value).decode("utf-8")


def create_postgres_engine(database_url: str, **kwargs: Any) -> AsyncEngine:
    """Create a SQLAlchemy AsyncEngine backed by Psycopg v3 and orjson JSONB serialization."""
    return create_async_engine(
        normalize_psycopg_url(database_url),
        json_serializer=_orjson_dumps,
        json_deserializer=orjson.loads,
        **kwargs,
    )


def split_sql_statements(sql_text: str) -> list[str]:
    """Split a DDL SQL script into statements, stripping comments and ignoring single-quoted semicolons.

    Assumes standard DDL without dollar-quoted blocks (``$$...$$``), backslash-escaped strings
    (``E'...'``), double-quoted identifiers containing semicolons, or nested block comments.
    """
    statements: list[str] = []
    buf: list[str] = []
    in_single_quote = False
    in_line_comment = False
    in_block_comment = False
    i = 0
    n = len(sql_text)
    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                buf.append(ch)
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue
        if in_single_quote:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":
                    buf.append(nxt)
                    i += 2
                    continue
                in_single_quote = False
            i += 1
            continue
        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == "'":
            in_single_quote = True
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def load_sql_statements(filename: str) -> list[str]:
    """Load and split a single-source SQL DDL file from packages/factory-core/src/eidos_factory/db/migrations/."""
    if "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".sql"):
        raise ValueError(f"Unsafe migration SQL filename: '{filename}'.")
    target = (MIGRATIONS_DIR / filename).resolve()
    if not target.is_relative_to(MIGRATIONS_DIR.resolve()) or not target.is_file():
        raise FileNotFoundError(f"Migration SQL file not found: '{filename}'.")
    return split_sql_statements(target.read_text(encoding="utf-8"))


def build_alembic_config(database_url: str | None = None) -> Config:
    """Build an Alembic Config bound to packaged scripts without configparser % interpolation."""
    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option("version_locations", str(ALEMBIC_DIR / "versions"))
    if database_url is not None:
        cfg.attributes["database_url"] = normalize_psycopg_url(database_url)
    return cfg


def run_upgrade(revision: str = "head", *, database_url: str | None = None, sql: bool = False) -> None:
    """Apply Alembic migrations up to revision (or emit offline PostgreSQL SQL when sql=True)."""
    cfg = build_alembic_config(database_url=database_url)
    command.upgrade(cfg, revision, sql=sql)


def run_downgrade(revision: str = "base", *, database_url: str | None = None, sql: bool = False) -> None:
    """Revert Alembic migrations down to revision (or emit offline PostgreSQL SQL when sql=True)."""
    cfg = build_alembic_config(database_url=database_url)
    command.downgrade(cfg, revision, sql=sql)
