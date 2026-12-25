"""Tests for Alembic PostgreSQL migrations, asyncpg URL normalization, and Python 3.14/orjson/fastyaml-rs stack."""

from __future__ import annotations

import ast
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from typer.testing import CliRunner

from eidos_factory.cli import app
from eidos_factory.db import (
    build_alembic_config,
    normalize_asyncpg_url,
    run_downgrade,
    run_upgrade,
    split_sql_statements,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


def test_alembic_migrations_offline_sql_and_stack_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-DB-ALEMBIC-MIGRATIONS: linear Alembic head, offline DDL emission, URL/SQL helpers, and stack policy."""
    # 1. Runtime and repo pins match Python 3.14
    assert sys.version_info >= (3, 14)
    assert (REPO_ROOT / ".python-version").read_text(encoding="utf-8").strip() == "3.14"
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.14"' in pyproject_text
    for dep in ('"fastyaml-rs>=', '"orjson>=', '"alembic>=', '"sqlalchemy[asyncio]>='):
        assert dep in pyproject_text
    assert "pyyaml" not in pyproject_text.lower()
    assert "uv python install 3.14" in (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    # 2. Zero stdlib json or PyYAML imports anywhere under src/eidos_factory/
    for py_file in sorted((REPO_ROOT / "src/eidos_factory").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"json", "yaml"}, py_file
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in {"json", "yaml"}, py_file

    # 3. Single linear Alembic head covering 0001 -> 0002
    cfg = build_alembic_config()
    scripts = ScriptDirectory.from_config(cfg)
    assert scripts.get_heads() == ["0002"]
    assert [rev.revision for rev in scripts.walk_revisions()] == ["0002", "0001"]

    # 4. Offline PostgreSQL upgrade/downgrade SQL emission contains full schema and reversibility
    upgrade_buf = io.StringIO()
    with redirect_stdout(upgrade_buf):
        run_upgrade("head", sql=True)
    upgrade_sql = upgrade_buf.getvalue()
    for table in ("repos", "spec_allocations", "tickets", "delta_locks", "worker_runs", "wave_batches", "audit_events"):
        assert f"CREATE TABLE {table}" in upgrade_sql
    assert "uq_tickets_awaiting_approval_pr" in upgrade_sql
    for col in ("gate_passed_at", "merged_at", "missed_conflict", "reverted"):
        assert f"ADD COLUMN IF NOT EXISTS {col}" in upgrade_sql
    assert ";;" not in upgrade_sql

    downgrade_buf = io.StringIO()
    with redirect_stdout(downgrade_buf):
        run_downgrade("0002:base", sql=True)
    downgrade_sql = downgrade_buf.getvalue()
    assert "DROP INDEX IF EXISTS uq_tickets_awaiting_approval_pr" in downgrade_sql
    assert "DROP COLUMN IF EXISTS reverted" in downgrade_sql
    assert "DROP TABLE IF EXISTS repos" in downgrade_sql

    # 5. normalize_asyncpg_url accepts postgres schemes and handles % characters without configparser interpolation
    assert normalize_asyncpg_url("postgres://u:p%40ss@db:5432/f") == "postgresql+asyncpg://u:p%40ss@db:5432/f"
    assert normalize_asyncpg_url("postgresql://u:p@db:5432/f") == "postgresql+asyncpg://u:p@db:5432/f"
    assert normalize_asyncpg_url("postgresql+asyncpg://u:p@db:5432/f") == "postgresql+asyncpg://u:p@db:5432/f"
    cfg_with_pct = build_alembic_config(database_url="postgres://u:p%40ss@db:5432/f")
    assert cfg_with_pct.attributes["database_url"] == "postgresql+asyncpg://u:p%40ss@db:5432/f"
    for bad_url in ("", "   ", "sqlite:///tmp.db", "mysql://db/f"):
        with pytest.raises(ValueError, match="DATABASE_URL"):
            normalize_asyncpg_url(bad_url)

    # 6. split_sql_statements strips comments and preserves semicolons inside single quotes
    stmts = split_sql_statements(
        "-- leading comment\n"
        "/* block; comment */ CREATE TABLE t (v TEXT DEFAULT 'a;b''c');\n"
        "INSERT INTO t VALUES ('x;y');\n"
        "SELECT 1"
    )
    assert len(stmts) == 3
    assert "DEFAULT 'a;b''c'" in stmts[0]
    assert "VALUES ('x;y')" in stmts[1]
    assert stmts[2] == "SELECT 1"

    # 7. CLI db-upgrade --sql emits DDL offline; missing DATABASE_URL fails closed without --sql
    cli_sql = runner.invoke(app, ["db-upgrade", "--sql"])
    assert cli_sql.exit_code == 0 and "CREATE TABLE repos" in cli_sql.output
    monkeypatch.delenv("DATABASE_URL", raising=False)
    cli_missing = runner.invoke(app, ["db-upgrade"])
    assert cli_missing.exit_code == 1 and "DATABASE_URL" in cli_missing.output
    monkeypatch.setenv("DATABASE_URL", "sqlite:///nope.db")
    cli_bad = runner.invoke(app, ["db-upgrade"])
    assert cli_bad.exit_code == 1 and "sqlite:///nope.db" not in cli_bad.output
    raw_dsn = "postgres://factory:s3cr3t@db.internal:5432/eidos"
    norm_dsn = "postgresql+asyncpg://factory:s3cr3t@db.internal:5432/eidos"
    monkeypatch.setenv("DATABASE_URL", raw_dsn)

    def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"failed on {raw_dsn} and {norm_dsn}")

    monkeypatch.setattr("eidos_factory.db.run_upgrade", _boom)
    cli_redact = runner.invoke(app, ["db-upgrade"])
    assert cli_redact.exit_code == 1
    assert "s3cr3t" not in cli_redact.output
    assert "[REDACTED]" in cli_redact.output
