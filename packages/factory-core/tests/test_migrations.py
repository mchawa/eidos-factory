"""Tests for Alembic PostgreSQL migrations, SQLModel parity, Psycopg v3 URL normalization, and stack policy."""

from __future__ import annotations

import ast
import io
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest
from alembic.script import ScriptDirectory
from sqlmodel import SQLModel
from typer.testing import CliRunner

import factory_core.db.models  # noqa: F401
from factory_core.cli import app
from factory_core.db import (
    build_alembic_config,
    create_postgres_engine,
    normalize_psycopg_url,
    run_downgrade,
    run_upgrade,
    split_sql_statements,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
runner = CliRunner()


def test_alembic_migrations_offline_sql_and_stack_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-DB-ALEMBIC-MIGRATIONS: linear Alembic head, SQLModel parity, Psycopg v3 URLs, and stack policy."""
    # 1. Runtime and repo pins match Python 3.14, SQLModel, Psycopg v3, Alembic, orjson, and fastyaml-rs
    assert sys.version_info >= (3, 14)
    assert (REPO_ROOT / ".python-version").read_text(encoding="utf-8").strip() == "3.14"
    pyprojects = [
        REPO_ROOT / "pyproject.toml",
        *sorted((REPO_ROOT / "packages").glob("*/pyproject.toml")),
        *sorted((REPO_ROOT / "apps").glob("*/pyproject.toml")),
    ]
    assert len(pyprojects) >= 6, f"Expected root + 5 Python workspace manifests, got {pyprojects}"
    combined_pyproject_text = "\n".join(p.read_text(encoding="utf-8") for p in pyprojects)
    assert 'requires-python = ">=3.14"' in (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for dep in (
        '"fastyaml-rs>=',
        '"orjson>=',
        '"alembic>=',
        '"sqlalchemy[asyncio]>=',
        '"sqlmodel>=',
        '"psycopg[binary]>=',
    ):
        assert dep in combined_pyproject_text
    assert "pyyaml" not in combined_pyproject_text.lower()
    assert "asyncpg" not in combined_pyproject_text.lower()
    assert "uv python install 3.14" in (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")

    # 2. Zero stdlib json, PyYAML, or asyncpg imports anywhere under packages/*/src or apps/*/src
    source_roots = [
        REPO_ROOT / "packages/factory-core/src/factory_core",
        REPO_ROOT / "apps/intake/src/intake",
        REPO_ROOT / "apps/index-service/src/index_service",
        REPO_ROOT / "apps/console-api/src/console_api",
        REPO_ROOT / "apps/worker/src/worker",
    ]
    assert all(src_root.is_dir() for src_root in source_roots), f"Missing Python source roots: {source_roots}"
    py_files = [py_file for src_root in source_roots for py_file in sorted(src_root.rglob("*.py"))]
    assert py_files
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"json", "yaml", "asyncpg"}, py_file
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in {"json", "yaml", "asyncpg"}, py_file

    # 3. Single linear Alembic head covering 0001 -> 0002 -> 0003 -> 0004 -> 0005 -> 0006
    import subprocess

    from alembic.config import Config

    cfg = build_alembic_config()
    scripts = ScriptDirectory.from_config(cfg)
    assert scripts.get_heads() == ["0006"]
    assert [rev.revision for rev in scripts.walk_revisions()] == ["0006", "0005", "0004", "0003", "0002", "0001"]

    ini_path = REPO_ROOT / "packages/factory-core/alembic.ini"
    ini_scripts = ScriptDirectory.from_config(Config(str(ini_path)))
    assert ini_scripts.get_heads() == ["0006"]
    assert [rev.revision for rev in ini_scripts.walk_revisions()] == ["0006", "0005", "0004", "0003", "0002", "0001"]
    heads_proc = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "packages/factory-core/alembic.ini", "heads"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert heads_proc.returncode == 0, heads_proc.stderr
    assert "0006" in heads_proc.stdout

    # 4. Offline PostgreSQL upgrade/downgrade SQL emission contains full schema and reversibility
    upgrade_buf = io.StringIO()
    with redirect_stdout(upgrade_buf):
        run_upgrade("head", sql=True)
    upgrade_sql = upgrade_buf.getvalue()
    expected_tables = (
        "repos",
        "spec_allocations",
        "tickets",
        "delta_locks",
        "worker_runs",
        "wave_batches",
        "audit_events",
        "staged_artifacts",
        "circuit_breaker_state",
        "factory_settings",
        "provider_configs",
        "harness_configs",
        "mcp_servers",
        "agent_profiles",
        "agent_profile_revisions",
        "agent_profile_mcps",
        "allocation_rules",
        "runtime_leases",
    )
    for table in expected_tables:
        assert f"CREATE TABLE {table}" in upgrade_sql or f"CREATE TABLE IF NOT EXISTS {table}" in upgrade_sql
    assert "uq_tickets_awaiting_approval_pr" in upgrade_sql
    for col_name in (
        "gate_passed_at",
        "merged_at",
        "missed_conflict",
        "reverted",
        "draft_head_sha",
        "enabled",
        "clone_url",
        "token_env",
        "webhook_secret_env",
        "api_base_url",
        "agent_profile_id",
        "agent_version",
        "mcp_snapshot",
        "deployment_mode",
        "remote_index_config",
        "index_enabled",
        "index_history_depth",
        "index_max_snapshots",
    ):
        assert f"ADD COLUMN IF NOT EXISTS {col_name}" in upgrade_sql
    for idx_name in (
        "idx_tickets_repo_state",
        "idx_tickets_parent_ticket_id",
        "idx_tickets_repo_pr",
        "idx_worker_runs_ticket_id",
        "idx_audit_events_ticket_id",
        "idx_staged_artifacts_repo_ticket",
        "idx_agent_profile_revisions_entity",
        "idx_allocation_rules_stage_prio",
        "idx_runtime_leases_expires_at",
        "idx_runtime_leases_provider_agent",
    ):
        assert idx_name in upgrade_sql
    assert ";;" not in upgrade_sql

    # 5. SQLModel metadata tables, columns, and partial/concurrency indexes stay in parity with SQL DDL migrations
    assert set(SQLModel.metadata.tables) == set(expected_tables)
    altered_cols = {
        "tickets": {"gate_passed_at", "merged_at", "missed_conflict", "reverted", "draft_head_sha"},
        "repos": {
            "enabled",
            "clone_url",
            "token_env",
            "webhook_secret_env",
            "api_base_url",
            "index_enabled",
            "index_history_depth",
            "index_max_snapshots",
        },
        "worker_runs": {"agent_profile_id", "agent_version", "mcp_snapshot"},
        "factory_settings": {"deployment_mode", "remote_index_config"},
    }
    for table_name in expected_tables:
        match = re.search(rf"CREATE TABLE (?:IF NOT EXISTS )?{table_name}\s*\((.*?)\n\);", upgrade_sql, re.DOTALL)
        assert match is not None, table_name
        sql_cols: set[str] = set()
        for raw_line in match.group(1).splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("PRIMARY KEY", "UNIQUE", "CHECK", "FOREIGN KEY", "'", ")")):
                continue
            sql_cols.add(line.split()[0])
        if table_name in altered_cols:
            sql_cols.update(altered_cols[table_name])
        model_cols = set(SQLModel.metadata.tables[table_name].columns.keys())
        assert model_cols == sql_cols, f"Column drift on {table_name}: model={model_cols} sql={sql_cols}"
    ticket_indexes = {idx.name for idx in SQLModel.metadata.tables["tickets"].indexes}
    lock_indexes = {idx.name for idx in SQLModel.metadata.tables["delta_locks"].indexes}
    worker_run_indexes = {idx.name for idx in SQLModel.metadata.tables["worker_runs"].indexes}
    audit_indexes = {idx.name for idx in SQLModel.metadata.tables["audit_events"].indexes}
    artifact_indexes = {idx.name for idx in SQLModel.metadata.tables["staged_artifacts"].indexes}
    assert {
        "uq_tickets_awaiting_approval_pr",
        "idx_tickets_repo_state",
        "idx_tickets_parent_ticket_id",
        "idx_tickets_repo_pr",
    } <= ticket_indexes
    assert "idx_delta_locks_active" in lock_indexes
    assert "idx_worker_runs_ticket_id" in worker_run_indexes
    assert "idx_audit_events_ticket_id" in audit_indexes
    assert "idx_staged_artifacts_repo_ticket" in artifact_indexes

    expected_constraints = {
        "repos": {
            "repos_slug_key",
            "repos_forge_check",
            "repos_index_history_depth_check",
            "repos_index_max_snapshots_check",
        },
        "spec_allocations": {"spec_allocations_pkey", "spec_allocations_prefix_check"},
        "tickets": {
            "tickets_repo_id_external_forge_external_issue_id_key",
            "tickets_mode_check",
            "tickets_state_check",
        },
        "delta_locks": {
            "delta_locks_pkey",
            "delta_locks_scope_kind_check",
            "delta_locks_operation_check",
            "delta_locks_lock_state_check",
        },
        "worker_runs": {"worker_runs_stage_check"},
        "wave_batches": {"wave_batches_state_check"},
        "staged_artifacts": {"staged_artifacts_pkey"},
        "circuit_breaker_state": {
            "circuit_breaker_state_pkey",
            "circuit_breaker_state_state_check",
            "circuit_breaker_state_failure_rate_check",
        },
        "factory_settings": {
            "factory_settings_pkey",
            "factory_settings_id_check",
            "factory_settings_deployment_mode_check",
        },
        "provider_configs": {
            "provider_configs_pkey",
            "provider_configs_max_concurrent_runs_check",
            "provider_configs_backoff_max_retries_check",
        },
        "harness_configs": {
            "harness_configs_pkey",
            "harness_configs_name_check",
            "harness_configs_default_timeout_seconds_check",
            "harness_configs_max_turns_per_stage_check",
        },
        "mcp_servers": {
            "mcp_servers_slug_key",
            "mcp_servers_transport_check",
            "mcp_servers_risk_level_check",
            "mcp_servers_version_check",
        },
        "agent_profiles": {
            "agent_profiles_slug_key",
            "agent_profiles_role_check",
            "agent_profiles_max_concurrent_runs_check",
            "agent_profiles_version_check",
        },
        "agent_profile_revisions": {
            "agent_profile_revisions_entity_version_key",
            "agent_profile_revisions_entity_kind_check",
            "agent_profile_revisions_version_check",
        },
        "agent_profile_mcps": {"agent_profile_mcps_pkey"},
        "allocation_rules": {"allocation_rules_mode_check", "allocation_rules_stage_check"},
        "runtime_leases": {"runtime_leases_pkey"},
    }
    for table_name, required_names in expected_constraints.items():
        actual_names = {c.name for c in SQLModel.metadata.tables[table_name].constraints if c.name}
        assert required_names.issubset(actual_names), f"Constraint drift on {table_name}: {actual_names}"

    downgrade_buf = io.StringIO()
    with redirect_stdout(downgrade_buf):
        run_downgrade("0006:base", sql=True)
    downgrade_sql = downgrade_buf.getvalue()
    assert "DROP COLUMN IF EXISTS deployment_mode" in downgrade_sql
    assert "DROP COLUMN IF EXISTS remote_index_config" in downgrade_sql
    assert "DROP COLUMN IF EXISTS index_enabled" in downgrade_sql
    assert "DROP TABLE IF EXISTS runtime_leases" in downgrade_sql
    assert "DROP TABLE IF EXISTS factory_settings" in downgrade_sql
    assert "DROP TABLE IF EXISTS circuit_breaker_state" in downgrade_sql
    assert "DROP TABLE IF EXISTS staged_artifacts" in downgrade_sql
    assert "DROP COLUMN IF EXISTS draft_head_sha" in downgrade_sql
    assert "DROP INDEX IF EXISTS uq_tickets_awaiting_approval_pr" in downgrade_sql
    assert "DROP COLUMN IF EXISTS reverted" in downgrade_sql
    assert "DROP TABLE IF EXISTS repos" in downgrade_sql

    # 6. normalize_psycopg_url accepts postgres schemes (case-insensitive), rejects hostless/invalid DSNs, handles % safely
    assert normalize_psycopg_url("postgres://u:p%40ss@db:5432/f") == "postgresql+psycopg://u:p%40ss@db:5432/f"
    assert normalize_psycopg_url("POSTGRES://u:p%40ss@db:5432/f") == "postgresql+psycopg://u:p%40ss@db:5432/f"
    assert normalize_psycopg_url("postgresql://u:p@db:5432/f") == "postgresql+psycopg://u:p@db:5432/f"
    assert normalize_psycopg_url("PostgreSQL://u:p@db:5432/f") == "postgresql+psycopg://u:p@db:5432/f"
    assert normalize_psycopg_url("postgresql+psycopg://u:p@db:5432/f") == "postgresql+psycopg://u:p@db:5432/f"
    assert normalize_psycopg_url("PostgreSQL+Psycopg://u:p@db:5432/f") == "postgresql+psycopg://u:p@db:5432/f"
    assert (
        normalize_psycopg_url("postgresql:///eidos_factory?host=/var/run/postgresql")
        == "postgresql+psycopg:///eidos_factory?host=/var/run/postgresql"
    )
    cfg_with_pct = build_alembic_config(database_url="postgres://u:p%40ss@db:5432/f")
    assert cfg_with_pct.attributes["database_url"] == "postgresql+psycopg://u:p%40ss@db:5432/f"
    for bad_url in (
        "",
        "   ",
        "no-scheme",
        "sqlite:///tmp.db",
        "mysql://db/f",
        "postgresql+asyncpg://u:p@db/f",
        "postgresql://",
        "postgres://",
        "postgresql+psycopg://",
        "postgresql:///",
        "postgresql://?sslmode=require",
        "postgresql://user@",
        "postgresql://:5432/",
        "postgresql://u:s3cr3t@[::1/db",
    ):
        with pytest.raises(ValueError, match="DATABASE_URL") as exc_info:
            normalize_psycopg_url(bad_url)
        assert "s3cr3t" not in str(exc_info.value)

    engine = create_postgres_engine("postgresql://u:p@localhost:5432/eidos")
    assert engine.url.drivername == "postgresql+psycopg"
    dialect: Any = engine.sync_engine.dialect
    assert dialect._json_serializer({"a": 1}) == '{"a":1}'
    assert dialect._json_deserializer('{"a":1}') == {"a": 1}

    # 7. split_sql_statements strips comments and preserves semicolons inside single quotes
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

    # 8. CLI db-upgrade --sql emits DDL offline even with invalid ambient DATABASE_URL; missing/failing DSNs fail closed and redact passwords
    monkeypatch.setenv("DATABASE_URL", "sqlite:///invalid-ambient.db")
    cli_sql = runner.invoke(app, ["db-upgrade", "--sql"])
    assert cli_sql.exit_code == 0 and "CREATE TABLE repos" in cli_sql.output and "staged_artifacts" in cli_sql.output
    monkeypatch.delenv("DATABASE_URL", raising=False)
    cli_missing = runner.invoke(app, ["db-upgrade"])
    assert cli_missing.exit_code == 1 and "DATABASE_URL" in cli_missing.output
    monkeypatch.setenv("DATABASE_URL", "sqlite:///nope.db")
    cli_bad = runner.invoke(app, ["db-upgrade"])
    assert cli_bad.exit_code == 1 and "sqlite:///nope.db" not in cli_bad.output
    raw_dsn = "postgres://factory:s3cr3t%40pass@db.internal:5432/eidos"
    norm_dsn = "postgresql+psycopg://factory:s3cr3t%40pass@db.internal:5432/eidos"
    monkeypatch.setenv("DATABASE_URL", raw_dsn)

    def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError(f"failed on {raw_dsn}, {norm_dsn}, isolated=s3cr3t@pass and s3cr3t%40pass")

    monkeypatch.setattr("factory_core.db.run_upgrade", _boom)
    cli_redact = runner.invoke(app, ["db-upgrade"])
    assert cli_redact.exit_code == 1
    assert "s3cr3t" not in cli_redact.output
    assert "[REDACTED]" in cli_redact.output
