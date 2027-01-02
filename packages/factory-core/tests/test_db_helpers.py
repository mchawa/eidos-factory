"""Tests for INV-DB-SHARED-ENGINE-HELPERS: table-free engine, Alembic helpers, DSN redaction, and typed DB records."""

from __future__ import annotations

import ast
import asyncio
import io
import os
import sys
from contextlib import contextmanager, redirect_stdout
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKeyConstraint,
    Index,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    pool,
    text,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

import factory_core.db as factory_db
from factory_core.db import (
    POLLER_LEADER_LOCK_KEY,
    JobStateConflictError,
    QueueStats,
    RepoPollStateRecord,
    RepoUpsertInput,
    SnapshotCreate,
    audit_to_record,
    build_alembic_config,
    check_db_health,
    create_async_db_engine,
    create_postgres_engine,
    create_session_factory,
    enqueue_index_job_in_session,
    ensure_utc,
    job_to_record,
    normalize_psycopg_url,
    normalize_repo_slug,
    poll_state_to_record,
    redact_dsn_secrets,
    repo_to_record,
    run_alembic_env,
    run_downgrade,
    run_migration_cli,
    run_upgrade,
    settings_to_record,
    snapshot_to_record,
    token_to_record,
    truncate_error_message,
    validate_forge,
    validate_job_status,
    validate_repo_bounds,
    validate_server_settings_bounds,
    validate_token_policy,
    validate_trigger_source,
)
from factory_core.db.types import _escape_ilike

REPO_ROOT = Path(__file__).resolve().parents[3]
CORE_ROOT = REPO_ROOT / "packages/factory-core"
CORE_DB_DIR = CORE_ROOT / "src/factory_core/db"
_TEST_DB_URL = os.environ.get("EIDOS_FACTORY_TEST_DATABASE_URL", "").strip()


def _scaffold_temp_alembic(tmp_path: Path) -> Path:
    """Create a self-contained minimal Alembic environment in tmp_path powered by factory_core.db.alembic_helpers."""
    alembic_dir = tmp_path / "alembic"
    migrations_dir = alembic_dir / "migrations"
    versions_dir = migrations_dir / "versions"
    versions_dir.mkdir(parents=True)

    ini_path = alembic_dir / "alembic.ini"
    ini_path.write_text(
        "[alembic]\nscript_location = %(here)s/migrations\nversion_table = alembic_version_demo\n",
        encoding="utf-8",
    )
    (migrations_dir / "env.py").write_text(
        "from sqlalchemy import MetaData\n"
        "from factory_core.db.alembic_helpers import run_alembic_env\n"
        "run_alembic_env(\n"
        "    target_metadata=MetaData(),\n"
        '    default_version_table="alembic_version_demo",\n'
        '    exclude_tables=frozenset({"sibling_items", "alembic_version_sibling"}),\n'
        ")\n",
        encoding="utf-8",
    )
    (versions_dir / "0001_demo.py").write_text(
        "import sqlalchemy as sa\n"
        "from alembic import op\n"
        'revision = "0001"\n'
        "down_revision = None\n"
        "branch_labels = None\n"
        "depends_on = None\n"
        "def upgrade() -> None:\n"
        "    op.create_table(\n"
        '        "demo_items",\n'
        '        sa.Column("id", sa.BigInteger(), primary_key=True),\n'
        "        sa.Column(\"label\", sa.Text(), nullable=False, server_default=sa.text(\"'a;b''c'\")),\n"
        "    )\n"
        "def downgrade() -> None:\n"
        '    op.drop_table("demo_items")\n',
        encoding="utf-8",
    )
    return ini_path


class _MappingResult:
    def __init__(self, row: dict[str, Any]) -> None:
        self._row = row

    def mappings(self) -> _MappingResult:
        return self

    def one(self) -> dict[str, Any]:
        return self._row


class _SimpleResult:
    def __init__(self, scalar: Any = None) -> None:
        self._scalar = scalar

    def scalar(self) -> Any:
        return self._scalar

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar


class _FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.executed_sql: list[str] = []
        self.executed_params: list[Any] = []

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        sql = str(stmt.compile(dialect=postgresql.dialect())) if hasattr(stmt, "compile") else str(stmt)
        self.executed_sql.append(sql)
        self.executed_params.append(params)
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


@pytest.mark.invariant
def test_shared_db_engine_dsn_redaction_and_alembic_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-DB-SHARED-ENGINE-HELPERS: table-free factory_core.db, DSN guards/redaction, engine, alembic_helpers, and types."""
    # 1. factory_core.db is strictly table-free (no alembic.ini, ORM models, migrations, or seed helpers)
    assert sys.version_info >= (3, 14)
    assert (REPO_ROOT / ".python-version").read_text(encoding="utf-8").strip() == "3.14"
    assert not (CORE_ROOT / "alembic.ini").exists()
    for retired_name in ("models.py", "migrate.py", "seed.py", "migrations", "alembic"):
        assert not (CORE_DB_DIR / retired_name).exists(), retired_name
    assert sorted(p.name for p in CORE_DB_DIR.iterdir() if p.name != "__pycache__") == [
        "__init__.py",
        "alembic_helpers.py",
        "engine.py",
        "types.py",
    ]
    for retired_export in (
        "Repo",
        "IndexJob",
        "Snapshot",
        "ServerSettings",
        "seed_server_defaults",
        "ALEMBIC_DIR",
        "load_sql_statements",
        "split_sql_statements",
    ):
        assert retired_export not in factory_db.__all__
        assert not hasattr(factory_db, retired_export)

    # Zero stdlib json, PyYAML, asyncpg, or retired factory_core.db.{models,migrate,seed} imports across workspace src/
    source_roots = [
        CORE_ROOT / "src/factory_core",
        REPO_ROOT / "apps/api-index/src/api_index",
        REPO_ROOT / "apps/svc-embed/src/svc_embed",
        REPO_ROOT / "apps/worker-indexer/src/worker_indexer",
    ]
    assert all(src_root.is_dir() for src_root in source_roots)
    for src_root in source_roots:
        for py_file in sorted(src_root.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name.split(".")[0] not in {"json", "yaml", "asyncpg"}, py_file
                        assert not alias.name.startswith(
                            ("factory_core.db.models", "factory_core.db.migrate", "factory_core.db.seed")
                        ), py_file
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert node.module.split(".")[0] not in {"json", "yaml", "asyncpg"}, py_file
                    assert not node.module.startswith(
                        ("factory_core.db.models", "factory_core.db.migrate", "factory_core.db.seed")
                    ), py_file
                    if src_root == CORE_ROOT / "src/factory_core":
                        assert node.module.split(".")[0] != "sqlmodel", py_file

    # 2. normalize_psycopg_url: accepts PostgreSQL schemes, enforces %40 on unencoded '@', never leaks secrets
    assert normalize_psycopg_url("postgres://u:p%40ss@db:5432/f") == "postgresql+psycopg://u:p%40ss@db:5432/f"
    assert normalize_psycopg_url("POSTGRES://u:p%40ss@db:5432/f") == "postgresql+psycopg://u:p%40ss@db:5432/f"
    assert normalize_psycopg_url("postgresql://u:p@db:5432/f") == "postgresql+psycopg://u:p@db:5432/f"
    assert normalize_psycopg_url("PostgreSQL://u:p@db:5432/f") == "postgresql+psycopg://u:p@db:5432/f"
    assert normalize_psycopg_url("postgresql+psycopg://u:p@db:5432/f") == "postgresql+psycopg://u:p@db:5432/f"
    assert (
        normalize_psycopg_url("postgresql:///eidos_factory?host=/var/run/postgresql")
        == "postgresql+psycopg:///eidos_factory?host=/var/run/postgresql"
    )
    for bad_url in (
        "",
        "   ",
        "no-scheme",
        "sqlite:///tmp.db",
        "mysql://db/f",
        "postgresql+asyncpg://u:p@db/f",
        "postgresql://",
        "postgresql:///",
        "postgresql://?sslmode=require",
        "postgresql://user@",
        "postgresql://:5432/",
        "postgresql://u:s3cr3t@[::1/db",
        "postgresql://u:s3cr3t@db:0/eidos",
        "postgresql://u:s3cr3t@db:65536/eidos",
        "postgresql://u:s3cr3t@db:99999/eidos",
        "postgresql://u:s3cr3t@db:notaport/eidos",
        "postgresql://eidos:p@s3cr3t99@db.internal:5432/eidos_factory",
    ):
        with pytest.raises(ValueError, match="DATABASE_URL") as exc_info:
            normalize_psycopg_url(bad_url)
        assert "s3cr3t" not in str(exc_info.value)
    with pytest.raises(ValueError, match="%40") as exc_unencoded:
        normalize_psycopg_url("postgresql://eidos:p@ssw0rd99@db.internal:5432/eidos_factory")
    assert "ssw0rd99" not in str(exc_unencoded.value)

    # 3. Engine & session factories use Psycopg v3 and orjson JSONB serialization
    pg_engine = create_postgres_engine("postgresql://u:p@localhost:5432/eidos")
    assert pg_engine.url.drivername == "postgresql+psycopg"
    dialect: Any = pg_engine.sync_engine.dialect
    assert dialect._json_serializer({"a": 1}) == '{"a":1}'
    assert dialect._json_deserializer('{"a":1}') == {"a": 1}

    pooled_engine = create_async_db_engine("postgresql://u:p@localhost:5432/eidos", pool_size=5, max_overflow=10)
    assert pooled_engine.url.drivername == "postgresql+psycopg"
    assert create_session_factory(pooled_engine) is not None
    null_engine = create_async_db_engine("postgresql://u:p@localhost:5432/eidos", poolclass=pool.NullPool)
    assert null_engine.url.drivername == "postgresql+psycopg"

    # 4. redact_dsn_secrets scrubs raw/normalized DSNs, unencoded-@ userinfo & make_url fragments, and query secrets
    assert redact_dsn_secrets("unchanged", "") == "unchanged"
    unencoded_dsn = "postgresql://eidos:p@ssw0rd99@db.internal:5432/eidos_factory"
    scrubbed_unencoded = redact_dsn_secrets(
        "(psycopg.OperationalError) failed to resolve host 'ssw0rd99@db.internal' with ssw0rd99",
        unencoded_dsn,
    )
    assert "ssw0rd99" not in scrubbed_unencoded
    assert "psycopg.OperationalError" in scrubbed_unencoded
    assert "[REDACTED]" in scrubbed_unencoded

    query_secret_dsn = (
        "postgresql://eidos@db.internal:5432/eidos?password=q%40secret99&password=dupsecret88&sslpassword=certpass123"
    )
    scrubbed_query = redact_dsn_secrets(
        "auth failed password=q@secret99 encoded=q%40secret99 dup=dupsecret88 ssl=certpass123",
        query_secret_dsn,
    )
    assert "secret99" not in scrubbed_query
    assert "dupsecret88" not in scrubbed_query
    assert "certpass123" not in scrubbed_query
    assert scrubbed_query.count("[REDACTED]") >= 4

    malformed_scrub = redact_dsn_secrets("bad url postgresql://u:pw@[::1/db", "postgresql://u:pw@[::1/db")
    assert "postgresql://u:pw@[::1/db" not in malformed_scrub and "[REDACTED]" in malformed_scrub

    # 5. build_alembic_config, run_upgrade, run_downgrade, run_alembic_env (offline + online), and run_migration_cli
    ini_path = _scaffold_temp_alembic(tmp_path)
    cfg = build_alembic_config(
        ini_path,
        database_url="postgres://u:p%40ss@db:5432/f",
        version_table="alembic_version_custom",
    )
    assert cfg.attributes["database_url"] == "postgresql+psycopg://u:p%40ss@db:5432/f"
    assert cfg.attributes["version_table"] == "alembic_version_custom"
    with pytest.raises(FileNotFoundError):
        build_alembic_config(tmp_path / "missing_alembic.ini")

    up_buf = io.StringIO()
    with redirect_stdout(up_buf):
        run_upgrade(ini_path, revision="head", sql=True, version_table="alembic_version_custom")
    up_sql = up_buf.getvalue()
    assert "alembic_version_custom" in up_sql
    assert "CREATE TABLE demo_items" in up_sql
    assert "DEFAULT 'a;b''c'" in up_sql

    down_buf = io.StringIO()
    with redirect_stdout(down_buf):
        run_downgrade(ini_path, revision="0001:base", sql=True, version_table="alembic_version_custom")
    down_sql = down_buf.getvalue()
    assert "alembic_version_custom" in down_sql
    assert "DROP TABLE demo_items" in down_sql

    # Direct online- and offline-mode verification of run_alembic_env (version_table, compare flags, include_object)
    env_events: list[str] = []
    env_meta = MetaData()

    class _FakeSyncConn:
        pass

    class _FakeAsyncConn:
        async def __aenter__(self) -> _FakeAsyncConn:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def run_sync(self, fn: Any) -> None:
            env_events.append("run_sync")
            fn(_FakeSyncConn())

    class _FakeConnectable:
        def connect(self) -> _FakeAsyncConn:
            return _FakeAsyncConn()

        async def dispose(self) -> None:
            env_events.append("dispose")

    class _FakeAlembicContext:
        def __init__(self, *, offline: bool = False) -> None:
            self._offline = offline
            self.config = build_alembic_config(
                ini_path,
                database_url="postgres://u:p%40ss@db:5432/f",
                version_table="alembic_version_online",
            )
            self.configured: dict[str, Any] = {}

        def is_offline_mode(self) -> bool:
            return self._offline

        def configure(self, **kwargs: Any) -> None:
            self.configured = kwargs
            env_events.append(f"configure:{kwargs['version_table']}")

        @contextmanager
        def begin_transaction(self) -> Any:
            env_events.append("tx_begin")
            yield
            env_events.append("tx_end")

        def run_migrations(self) -> None:
            env_events.append("run_migrations")

    excluded_sibling = frozenset({"snapshots", "index_jobs", "repo_poll_state", "alembic_version_worker_indexer"})
    fake_ctx = _FakeAlembicContext(offline=False)
    monkeypatch.setattr("factory_core.db.alembic_helpers.context", fake_ctx)
    monkeypatch.setattr(
        "factory_core.db.alembic_helpers.create_postgres_engine",
        lambda dsn, **kw: env_events.append(f"engine:{dsn}:{kw['poolclass'].__name__}") or _FakeConnectable(),
    )
    run_alembic_env(
        target_metadata=env_meta,
        default_version_table="alembic_version_fallback",
        exclude_tables=excluded_sibling,
    )
    assert fake_ctx.configured["target_metadata"] is env_meta
    assert fake_ctx.configured["version_table"] == "alembic_version_online"
    assert fake_ctx.configured["compare_type"] is True
    assert fake_ctx.configured["compare_server_default"] is True
    include_object = fake_ctx.configured["include_object"]
    assert callable(include_object)
    assert env_events == [
        "engine:postgresql+psycopg://u:p%40ss@db:5432/f:NullPool",
        "run_sync",
        "configure:alembic_version_online",
        "tx_begin",
        "run_migrations",
        "tx_end",
        "dispose",
    ]

    # Offline mode also wires compare_type, compare_server_default, and include_object
    fake_offline_ctx = _FakeAlembicContext(offline=True)
    monkeypatch.setattr("factory_core.db.alembic_helpers.context", fake_offline_ctx)
    run_alembic_env(
        target_metadata=env_meta,
        default_version_table="alembic_version_fallback",
        exclude_tables=frozenset(),
    )
    assert fake_offline_ctx.configured["compare_type"] is True
    assert fake_offline_ctx.configured["compare_server_default"] is True
    empty_include_object = fake_offline_ctx.configured["include_object"]
    assert callable(empty_include_object)

    # Verify include_object excludes sibling tables & owned indexes/constraints while keeping owned tables intact
    shared_meta = MetaData()
    owned_repos = Table(
        "repos",
        shared_meta,
        Column("id", BigInteger, primary_key=True),
        Column("slug", Text, nullable=False),
        UniqueConstraint("slug", name="uq_repos_slug"),
        CheckConstraint("length(slug) > 0", name="ck_repos_slug"),
    )
    owned_idx = Index("idx_repos_slug", owned_repos.c.slug)
    sibling_snaps = Table(
        "snapshots",
        shared_meta,
        Column("id", BigInteger, primary_key=True),
        Column("commit_sha", Text, nullable=False),
        UniqueConstraint("commit_sha", name="uq_snapshots_sha"),
        CheckConstraint("length(commit_sha) > 0", name="ck_snapshots_sha"),
    )
    sibling_idx = Index("idx_snapshots_sha", sibling_snaps.c.commit_sha)
    sibling_jobs = Table(
        "index_jobs",
        shared_meta,
        Column("id", BigInteger, primary_key=True),
        Column("snapshot_id", BigInteger, nullable=True),
        ForeignKeyConstraint(["snapshot_id"], ["snapshots.id"], name="fk_jobs_snapshot"),
    )
    sibling_ver = Table(
        "alembic_version_worker_indexer",
        shared_meta,
        Column("version_num", Text, primary_key=True),
    )

    assert include_object(owned_repos, "repos", "table", True, None) is True
    assert include_object(owned_repos.c.slug, "slug", "column", True, None) is True
    assert include_object(owned_idx, "idx_repos_slug", "index", True, None) is True
    assert include_object(next(iter(owned_repos.constraints)), "uq_repos_slug", "unique_constraint", True, None) is True

    assert include_object(sibling_snaps, "snapshots", "table", True, None) is False
    assert include_object(sibling_snaps, None, "table", True, None) is False
    assert include_object(sibling_snaps.c.commit_sha, "commit_sha", "column", True, None) is False
    assert include_object(sibling_idx, "idx_snapshots_sha", "index", True, None) is False
    for constraint in sibling_snaps.constraints:
        if constraint.name:
            assert include_object(constraint, constraint.name, "unique_constraint", True, None) is False
    for fk in sibling_jobs.foreign_key_constraints:
        assert include_object(fk, fk.name, "foreign_key_constraint", True, None) is False
    assert include_object(sibling_ver, "alembic_version_worker_indexer", "table", True, None) is False
    assert include_object(sibling_ver.c.version_num, "version_num", "column", True, None) is False
    assert empty_include_object(sibling_snaps, "snapshots", "table", True, None) is True

    # Real Alembic compare_metadata against shared DB with sibling tables + sibling version table
    owned_only_meta = MetaData()
    owned_only_repos = Table(
        "repos",
        owned_only_meta,
        Column("id", BigInteger, primary_key=True),
        Column("slug", Text, nullable=False),
    )
    Index("idx_repos_slug", owned_only_repos.c.slug)

    mem_engine = create_engine("sqlite:///:memory:")
    try:
        shared_meta.create_all(mem_engine)
        with mem_engine.connect() as conn:
            unfiltered_mc = MigrationContext.configure(
                conn,
                opts={"version_table": "alembic_version_api_index", "include_object": empty_include_object},
            )
            unfiltered_diffs = compare_metadata(unfiltered_mc, owned_only_meta)
            dropped_unfiltered = {d[1].name for d in unfiltered_diffs if d[0] == "remove_table"}
            assert {"snapshots", "index_jobs", "alembic_version_worker_indexer"} <= dropped_unfiltered

            filtered_mc = MigrationContext.configure(
                conn,
                opts={
                    "version_table": "alembic_version_api_index",
                    "include_object": include_object,
                    "compare_type": True,
                    "compare_server_default": True,
                },
            )
            filtered_diffs = compare_metadata(filtered_mc, owned_only_meta)
            assert [d for d in filtered_diffs if d[0] in {"remove_table", "remove_index"}] == []
    finally:
        mem_engine.dispose()

    # Restore real alembic.context for run_migration_cli tests
    monkeypatch.undo()

    # run_migration_cli: offline --sql ignores bad ambient DSN; missing env fails closed; online + post_upgrade + redaction
    monkeypatch.setenv("DATABASE_URL", "sqlite:///invalid-ambient.db")
    sql_out = io.StringIO()
    with redirect_stdout(sql_out):
        rc_sql = run_migration_cli(
            ini_path,
            service_name="demo_svc.db.migrate",
            version_table="alembic_version_demo",
            argv=["--sql"],
        )
    assert rc_sql == 0 and "CREATE TABLE demo_items" in sql_out.getvalue()

    monkeypatch.delenv("DATABASE_URL", raising=False)
    err_missing = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err_missing)
    assert (
        run_migration_cli(
            ini_path,
            service_name="demo_svc.db.migrate",
            version_table="alembic_version_demo",
            argv=[],
        )
        == 1
    )
    assert "DATABASE_URL" in err_missing.getvalue()

    cli_events: list[str] = []

    def _fake_up(*_a: Any, **kw: Any) -> None:
        cli_events.append(f"upgrade:{kw.get('revision')}:{kw.get('version_table')}")

    class _DummyEngine:
        async def dispose(self) -> None:
            cli_events.append("dispose")

    async def _post_fn(_eng: Any) -> None:
        cli_events.append("post_upgrade")

    raw_dsn = "postgres://factory:s3cr3t%40pass@db.internal:5432/eidos"
    norm_dsn = "postgresql+psycopg://factory:s3cr3t%40pass@db.internal:5432/eidos"
    monkeypatch.setenv("DATABASE_URL", raw_dsn)
    monkeypatch.setattr("factory_core.db.alembic_helpers.run_upgrade", _fake_up)
    monkeypatch.setattr("factory_core.db.alembic_helpers.create_postgres_engine", lambda _u: _DummyEngine())
    assert (
        run_migration_cli(
            ini_path,
            service_name="demo_svc.db.migrate",
            version_table="alembic_version_demo",
            post_upgrade_fn=_post_fn,
            argv=[],
        )
        == 0
    )
    assert cli_events == ["upgrade:head:alembic_version_demo", "post_upgrade", "dispose"]

    # Non-head revision skips post_upgrade_fn
    cli_events.clear()
    assert (
        run_migration_cli(
            ini_path,
            service_name="demo_svc.db.migrate",
            version_table="alembic_version_demo",
            post_upgrade_fn=_post_fn,
            argv=["--revision", "0001"],
        )
        == 0
    )
    assert cli_events == ["upgrade:0001:alembic_version_demo"]

    def _boom(*_a: Any, **_kw: Any) -> None:
        raise RuntimeError(f"failed on {raw_dsn}, {norm_dsn}, isolated=s3cr3t@pass and s3cr3t%40pass")

    monkeypatch.setattr("factory_core.db.alembic_helpers.run_upgrade", _boom)
    err_redact = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err_redact)
    assert (
        run_migration_cli(
            ini_path,
            service_name="demo_svc.db.migrate",
            version_table="alembic_version_demo",
            argv=[],
        )
        == 1
    )
    assert "s3cr3t" not in err_redact.getvalue()
    assert "[REDACTED]" in err_redact.getvalue()

    # 7. db.types validators, DTOs, and helpers
    assert POLLER_LEADER_LOCK_KEY < 0
    assert ensure_utc(None) is None
    utc_dt = ensure_utc(datetime(2026, 12, 30, 12, 0, 0))
    assert utc_dt is not None and utc_dt.tzinfo == UTC
    tz_plus2 = ensure_utc(datetime(2026, 12, 30, 14, 0, 0, tzinfo=timezone(timedelta(hours=2))))
    assert tz_plus2 == datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    assert normalize_repo_slug(" Acme/Widgets/ ") == "acme/widgets"
    with pytest.raises(ValueError, match="slug"):
        normalize_repo_slug("  ")
    assert validate_forge("github") == "github"
    with pytest.raises(ValueError, match="forge"):
        validate_forge("svn")
    assert validate_trigger_source("webhook") == "webhook"
    with pytest.raises(ValueError, match="trigger_source"):
        validate_trigger_source("cron")
    assert validate_job_status("queued") == "queued"
    with pytest.raises(ValueError, match="status"):
        validate_job_status("stuck")
    validate_repo_bounds(history_depth=10, max_snapshots=5, poll_interval_seconds=60)
    for bad_repo_kw in ({"history_depth": 0}, {"max_snapshots": 101}, {"poll_interval_seconds": -1}):
        with pytest.raises(ValueError):
            validate_repo_bounds(**bad_repo_kw)
    validate_server_settings_bounds(
        default_history_depth=500,
        default_max_snapshots=5,
        default_poll_interval_seconds=300,
        default_rate_limit_rpm=120,
        presigned_ttl_seconds=300,
    )
    for bad_settings_kw in (
        {"default_history_depth": 0},
        {"default_max_snapshots": 0},
        {"default_poll_interval_seconds": -1},
        {"default_rate_limit_rpm": 0},
        {"presigned_ttl_seconds": 10},
    ):
        with pytest.raises(ValueError):
            validate_server_settings_bounds(**bad_settings_kw)
    assert validate_token_policy(role="read", scope_mode="selected_repos", token_hash="a" * 64, rate_limit_rpm=60) == (
        "read",
        "selected_repos",
        "a" * 64,
    )
    with pytest.raises(ValueError, match="role"):
        validate_token_policy(role="owner", scope_mode="all_repos", token_hash="a" * 64)
    with pytest.raises(ValueError, match="scope_mode"):
        validate_token_policy(role="read", scope_mode="none", token_hash="a" * 64)
    with pytest.raises(ValueError, match="all_repos"):
        validate_token_policy(role="admin", scope_mode="selected_repos", token_hash="a" * 64)
    with pytest.raises(ValueError, match="token_hash"):
        validate_token_policy(role="read", scope_mode="all_repos", token_hash="short")
    with pytest.raises(ValueError, match="rate_limit_rpm"):
        validate_token_policy(role="read", scope_mode="all_repos", token_hash="a" * 64, rate_limit_rpm=0)
    assert len(truncate_error_message("x" * 5000)) == 4000
    assert truncate_error_message("short") == "short"
    assert _escape_ilike(r"a\b%c_d") == r"a\\b\%c\_d"
    assert RepoUpsertInput(forge="github", slug="acme/app").default_branch == "main"
    assert (
        SnapshotCreate(
            repo_id=1,
            commit_sha="a" * 40,
            branch="main",
            schema_version="v3",
            embedding_schema_version="",
            uncompressed_sha256="1" * 64,
            uncompressed_bytes=10,
            zstd_object_key="k.zst",
            zstd_sha256="2" * 64,
            zstd_bytes=5,
            gzip_object_key="k.gz",
            gzip_sha256="3" * 64,
            gzip_bytes=6,
        ).has_embeddings
        is False
    )
    assert QueueStats(1, 1, 2, 3, 4, 1, 5, 0, 0).repos_total == 1
    assert isinstance(JobStateConflictError("conflict"), RuntimeError)

    # 8. Duck-typed row/mapping mappers (both mapping dicts and attribute objects)
    now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    assert settings_to_record({"id": 1, "updated_at": now}).id == 1
    assert settings_to_record(SimpleNamespace(id=1, updated_at=now)).default_history_depth == 500

    ps = poll_state_to_record(
        {
            "repo_id": 7,
            "last_polled_at": now,
            "last_remote_sha": "a" * 40,
            "poll_failure_count": 2,
            "next_poll_at": now,
            "updated_at": now,
        }
    )
    assert isinstance(ps, RepoPollStateRecord) and ps.repo_id == 7 and ps.poll_failure_count == 2

    repo_from_dict = repo_to_record(
        {
            "id": 7,
            "forge": "github",
            "slug": "acme/widgets",
            "default_branch": "main",
            "enabled": True,
            "index_enabled": True,
            "created_at": now,
            "updated_at": now,
        },
        poll_state=ps,
    )
    assert repo_from_dict.last_remote_sha == "a" * 40 and repo_from_dict.poll_failure_count == 2
    repo_from_obj = repo_to_record(
        SimpleNamespace(id=8, forge="gitlab", slug="acme/lib", default_branch="dev", created_at=now, updated_at=now)
    )
    assert repo_from_obj.id == 8 and repo_from_obj.poll_failure_count == 0

    snap_rec = snapshot_to_record(
        {
            "id": 11,
            "repo_id": 7,
            "commit_sha": "a" * 40,
            "branch": "main",
            "schema_version": "v3",
            "embedding_schema_version": "",
            "uncompressed_sha256": "1" * 64,
            "uncompressed_bytes": 100,
            "zstd_object_key": "k.zst",
            "zstd_sha256": "2" * 64,
            "zstd_bytes": 50,
            "gzip_object_key": "k.gz",
            "gzip_sha256": "3" * 64,
            "gzip_bytes": 60,
            "built_at": now,
        }
    )
    assert snap_rec.id == 11 and snap_rec.has_embeddings is False

    job_payload = {
        "id": 21,
        "repo_id": 7,
        "requested_sha": "b" * 40,
        "branch": "main",
        "trigger_source": "webhook",
        "status": "queued",
        "priority": 50,
        "attempts": 0,
        "max_attempts": 5,
        "run_after": now,
        "created_at": now,
        "updated_at": now,
    }
    assert job_to_record(job_payload).id == 21
    assert job_to_record(SimpleNamespace(**job_payload)).priority == 50

    tok_rec = token_to_record(
        SimpleNamespace(
            id=31,
            name="ci",
            token_prefix="eidos_rk_0000000",
            token_hash="a" * 64,
            role="read",
            scope_mode="selected_repos",
            created_at=now,
        ),
        repo_ids=[9, 7, 7],
    )
    assert tok_rec.id == 31 and tok_rec.repo_ids == (7, 9)

    assert audit_to_record(
        {
            "id": 41,
            "actor": "admin",
            "action": "test",
            "target_type": "repo",
            "target_id": "7",
            "details": {"k": "v"},
            "created_at": now,
        }
    ).details == {"k": "v"}
    assert (
        audit_to_record(
            SimpleNamespace(
                id=42, actor="admin", action="test", target_type="repo", target_id="7", details=None, created_at=now
            )
        ).details
        == {}
    )

    # 9. check_db_health & pure-SQL enqueue_index_job_in_session (NOW() and explicit run_after branches)
    async def _run_async_checks() -> None:
        class _Conn:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            async def __aenter__(self) -> _Conn:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

            async def execute(self, _stmt: Any) -> _SimpleResult:
                if self.mode == "error":
                    raise OperationalError("SELECT 1", {}, Exception("down"))
                if self.mode == "hang":
                    await asyncio.sleep(2.0)
                return _SimpleResult(scalar=1)

        class _Eng:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            def connect(self) -> _Conn:
                return _Conn(self.mode)

        assert await check_db_health(cast(Any, _Eng("ok")), timeout_seconds=1.0) is True
        assert await check_db_health(cast(Any, _Eng("error")), timeout_seconds=1.0) is False
        assert await check_db_health(cast(Any, _Eng("hang")), timeout_seconds=0.05) is False

        # NOW() branch with Result.mappings().one() and plain-string default_branch
        sess_now = _FakeSession([_SimpleResult(), _SimpleResult(scalar="main"), _MappingResult(job_payload)])
        enq_now = await enqueue_index_job_in_session(
            sess_now,
            repo_id=7,
            requested_sha="b" * 40,
            branch="   ",
            trigger_source="webhook",
            priority=50,
            max_attempts=5,
        )
        assert enq_now.id == 21 and enq_now.attempts == 0 and enq_now.max_attempts == 5
        assert "pg_advisory_xact_lock" in sess_now.executed_sql[0]
        assert "SELECT default_branch FROM repos" in sess_now.executed_sql[1]
        assert "ON CONFLICT (repo_id, branch) WHERE status = 'queued'" in sess_now.executed_sql[2]
        assert "attempts = 0" in sess_now.executed_sql[2] and "error_message = NULL" in sess_now.executed_sql[2]
        assert sess_now.executed_params[2]["branch"] == "main"

        # Explicit run_after branch with scalar_one() fallback and object repo_res
        sess_ra = _FakeSession(
            [
                _SimpleResult(),
                _SimpleResult(scalar=SimpleNamespace(default_branch="release")),
                _SimpleResult(scalar=SimpleNamespace(**job_payload)),
            ]
        )
        enq_ra = await enqueue_index_job_in_session(
            sess_ra,
            repo_id=7,
            requested_sha="b" * 40,
            trigger_source="poll",
            priority=80,
            max_attempts=3,
            run_after=datetime(2026, 12, 30, 12, 5, 0),
        )
        assert enq_ra.id == 21
        assert sess_ra.executed_params[2]["branch"] == "release"
        assert sess_ra.executed_params[2]["run_after"] == datetime(2026, 12, 30, 12, 5, 0, tzinfo=UTC)

        sess_missing = _FakeSession([_SimpleResult(), _SimpleResult(scalar=None)])
        with pytest.raises(KeyError):
            await enqueue_index_job_in_session(sess_missing, repo_id=999)
        with pytest.raises(ValueError, match="max_attempts"):
            await enqueue_index_job_in_session(sess_missing, repo_id=7, max_attempts=0)
        with pytest.raises(ValueError, match="max_attempts"):
            await enqueue_index_job_in_session(sess_missing, repo_id=7, max_attempts=cast(Any, True))
        for bad_priority in (-1, 1001, True, "50"):
            with pytest.raises(ValueError, match="priority"):
                await enqueue_index_job_in_session(sess_missing, repo_id=7, priority=cast(Any, bad_priority))
        for bad_branch in ("-evil", "a..b", "bad\x00branch", 123):
            with pytest.raises(ValueError, match=r"[Bb]ranch"):
                await enqueue_index_job_in_session(sess_missing, repo_id=7, branch=cast(Any, bad_branch))

    asyncio.run(_run_async_checks())


def test_db_engine_pool_config_and_keepalives(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify M25 + L-WORKER-5: env-configurable pool sizing (5/10/1800 defaults) and PostgreSQL TCP keepalives."""
    from factory_core.db import (
        DEFAULT_DB_MAX_OVERFLOW,
        DEFAULT_DB_POOL_RECYCLE,
        DEFAULT_DB_POOL_SIZE,
        DEFAULT_PG_KEEPALIVE_CONNECT_ARGS,
    )

    assert DEFAULT_DB_POOL_SIZE == 5
    assert DEFAULT_DB_MAX_OVERFLOW == 10
    assert DEFAULT_DB_POOL_RECYCLE == 1800
    assert DEFAULT_PG_KEEPALIVE_CONNECT_ARGS == {
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    }

    captured: list[dict[str, Any]] = []
    real_create = factory_db.engine.create_async_engine

    def _spy_create_async_engine(url: str, **kwargs: Any) -> Any:
        captured.append({"url": url, **kwargs})
        return real_create(url, **kwargs)

    monkeypatch.setattr("factory_core.db.engine.create_async_engine", _spy_create_async_engine)
    for var in ("DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_POOL_RECYCLE"):
        monkeypatch.delenv(var, raising=False)

    # Defaults: pool_size=5, max_overflow=10, pool_recycle=1800 + libpq TCP keepalives
    create_async_db_engine("postgresql://u:p@localhost:5432/eidos")
    assert captured[-1]["pool_size"] == 5
    assert captured[-1]["max_overflow"] == 10
    assert captured[-1]["pool_recycle"] == 1800
    assert captured[-1]["connect_args"] == DEFAULT_PG_KEEPALIVE_CONNECT_ARGS

    # Env overrides
    monkeypatch.setenv("DB_POOL_SIZE", "8")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "16")
    monkeypatch.setenv("DB_POOL_RECYCLE", "900")
    caller_connect = {"keepalives_idle": 45, "application_name": "api-index"}
    create_async_db_engine("postgresql://u:p@localhost:5432/eidos", connect_args=caller_connect)
    assert captured[-1]["pool_size"] == 8
    assert captured[-1]["max_overflow"] == 16
    assert captured[-1]["pool_recycle"] == 900
    assert captured[-1]["connect_args"] == {
        "keepalives": 1,
        "keepalives_idle": 45,
        "keepalives_interval": 10,
        "keepalives_count": 5,
        "application_name": "api-index",
    }
    assert caller_connect == {"keepalives_idle": 45, "application_name": "api-index"}

    # Explicit kwargs win over env vars
    create_async_db_engine("postgresql://u:p@localhost:5432/eidos", pool_size=3, max_overflow=4, pool_recycle=600)
    assert captured[-1]["pool_size"] == 3
    assert captured[-1]["max_overflow"] == 4
    assert captured[-1]["pool_recycle"] == 600

    # Invalid pool env / explicit values fail fast
    monkeypatch.setenv("DB_POOL_SIZE", "not-an-int")
    with pytest.raises(ValueError, match="DB_POOL_SIZE"):
        create_async_db_engine("postgresql://u:p@localhost:5432/eidos")
    monkeypatch.setenv("DB_POOL_SIZE", "0")
    with pytest.raises(ValueError, match="DB_POOL_SIZE"):
        create_async_db_engine("postgresql://u:p@localhost:5432/eidos")
    monkeypatch.delenv("DB_POOL_SIZE", raising=False)
    with pytest.raises(ValueError, match="DB_POOL_SIZE"):
        create_async_db_engine("postgresql://u:p@localhost:5432/eidos", pool_size=cast(Any, True))
    with pytest.raises(ValueError, match="DB_POOL_RECYCLE"):
        create_async_db_engine("postgresql://u:p@localhost:5432/eidos", pool_recycle=-5)


@pytest.mark.postgres
@pytest.mark.skipif(
    not _TEST_DB_URL,
    reason="Set EIDOS_FACTORY_TEST_DATABASE_URL to run live PostgreSQL 18 integration tests.",
)
def test_live_postgres_engine_health_probe() -> None:
    """Exercise table-free Psycopg v3 async engine, check_db_health, and session factory against live PostgreSQL 18."""
    assert _TEST_DB_URL

    async def _exercise() -> None:
        engine = create_async_db_engine(_TEST_DB_URL)
        try:
            assert await check_db_health(engine) is True
            factory = create_session_factory(engine)
            async with factory() as session:
                val = (await session.execute(text("SELECT 1"))).scalar_one()
                assert val == 1
        finally:
            await engine.dispose()

    asyncio.run(_exercise())
