"""Unit SQL compilation/mock tests and live PostgreSQL 18 integration tests for PostgresApiIndexRepository."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg.errors
import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

from api_index.db.migrate import run_downgrade, run_upgrade
from api_index.db.models import ApiToken, AuditEvent, DiscoverySource, ForgeCredential, Repo, ServerSettings
from api_index.db.seed import seed_server_defaults, seed_server_defaults_in_session
from api_index.repositories import PostgresApiIndexRepository
from api_index.repositories.postgres import _is_undefined_table_error
from api_index.services.auth import TokenAuthenticator, generate_api_token
from factory_core.db.engine import create_async_db_engine
from factory_core.db.types import CredentialInUseError, JobStateConflictError, RepoUpsertInput


class _FakeResult:
    def __init__(
        self,
        *,
        scalar: Any = None,
        scalars: list[Any] | None = None,
        rows: list[Any] | None = None,
        one: Any = None,
        one_or_none: Any = None,
        mappings_rows: list[dict[str, Any]] | None = None,
        rowcount: int = 1,
    ) -> None:
        self._scalar = scalar
        self._scalars = scalars if scalars is not None else ([] if scalar is None else [scalar])
        self._rows = rows if rows is not None else []
        self._one = one
        self._one_or_none = one_or_none
        self._mappings_rows = mappings_rows if mappings_rows is not None else []
        self.rowcount = rowcount

    def scalar(self) -> Any:
        return self._scalar

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def scalars(self) -> _FakeResult:
        return self

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        if self._mappings_rows:
            return self._mappings_rows
        return self._rows if self._rows else self._scalars

    def one(self) -> Any:
        if self._mappings_rows:
            return self._mappings_rows[0]
        return self._one

    def one_or_none(self) -> Any:
        if self._mappings_rows:
            return self._mappings_rows[0]
        return self._one_or_none


class _RecordingSession:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.compiled_sql: list[str] = []
        self.compiled_params: list[dict[str, Any]] = []
        self.added: list[Any] = []
        self.rollbacks = 0

    @asynccontextmanager
    async def begin(self) -> AsyncGenerator[None]:
        yield

    @asynccontextmanager
    async def begin_nested(self) -> AsyncGenerator[None]:
        yield

    async def rollback(self) -> None:
        self.rollbacks += 1

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None and hasattr(obj, "id"):
            obj.id = 1
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        del params
        if hasattr(stmt, "compile"):
            compiled = stmt.compile(dialect=postgresql.dialect())
            self.compiled_sql.append(str(compiled))
            self.compiled_params.append(dict(compiled.params))
        else:
            self.compiled_sql.append(str(stmt))
            self.compiled_params.append({})
        if not self._responses:
            return _FakeResult()
        nxt = self._responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


def _make_repo(responses: list[Any]) -> tuple[PostgresApiIndexRepository, _RecordingSession]:
    sess = _RecordingSession(responses)

    @asynccontextmanager
    async def _factory() -> AsyncGenerator[_RecordingSession]:
        yield sess

    return PostgresApiIndexRepository(session_factory=_factory), sess


def test_postgres_api_index_repository_sql_paths() -> None:
    """Verify PostgreSQL SQL compilation and edge paths across every PostgresApiIndexRepository method."""
    with pytest.raises(ValueError, match="engine or session_factory"):
        PostgresApiIndexRepository()

    now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)

    async def _run() -> None:
        # 1. check_health (verifies all 7 API_INDEX_METADATA core tables via to_regclass, missing table -> False, error -> False)
        repo_ok, sess_ok = _make_repo([_FakeResult(scalar=True)])
        assert await repo_ok.check_health() is True
        assert sess_ok.compiled_sql
        for core_tbl in (
            "api_token_repos",
            "api_tokens",
            "audit_events",
            "discovery_sources",
            "forge_credentials",
            "repos",
            "server_settings",
        ):
            assert f"to_regclass('{core_tbl}') IS NOT NULL" in sess_ok.compiled_sql[0]
        repo_missing_tbl, _ = _make_repo([_FakeResult(scalar=False)])
        assert await repo_missing_tbl.check_health() is False
        repo_err, _ = _make_repo([OperationalError("SELECT", {}, Exception("down"))])
        assert await repo_err.check_health() is False
        repo_timeout, _ = _make_repo([TimeoutError("pg stalled")])
        assert await repo_timeout.check_health() is False

        # 2. ServerSettings get, atomic ON CONFLICT DO UPDATE (incl. portal_enabled), and seed_server_defaults
        s_model = ServerSettings(id=1, portal_enabled=True, updated_at=now)
        repo_s, sess_s = _make_repo([_FakeResult(scalar=s_model), _FakeResult(scalar=s_model)])
        got_s = await repo_s.get_server_settings()
        assert got_s is not None and got_s.id == 1 and got_s.portal_enabled is True
        upd_s = await repo_s.update_server_settings(
            enable_embeddings=False,
            default_history_depth=600,
            default_max_snapshots=8,
            default_poll_interval_seconds=120,
            public_api_url="https://api.example.com",
            default_rate_limit_rpm=200,
            presigned_redirect_enabled=True,
            presigned_ttl_seconds=600,
            portal_enabled=True,
        )
        assert upd_s.id == 1 and upd_s.portal_enabled is True
        assert any("ON CONFLICT (id) DO UPDATE" in sql and "portal_enabled" in sql for sql in sess_s.compiled_sql)

        repo_s_clr, _ = _make_repo([_FakeResult(scalar=s_model)])
        await repo_s_clr.update_server_settings(clear_public_api_url=True)

        seed_sess = _RecordingSession([_FakeResult(), _FakeResult(scalar=s_model)])
        seeded = await seed_server_defaults_in_session(seed_sess)
        assert seeded.id == 1
        assert any("ON CONFLICT (id) DO NOTHING" in sql for sql in seed_sess.compiled_sql)

        repo_seed_none, _ = _make_repo([_FakeResult(scalar=None), _FakeResult(scalar=s_model)])
        assert (await seed_server_defaults(repo_seed_none)).id == 1
        repo_seed_existing, _ = _make_repo([_FakeResult(scalar=s_model)])
        assert (await seed_server_defaults(repo_seed_existing)).id == 1

        # 3. Repos create, IntegrityError duplicate, bulk_upsert, upsert, get (joined + fallback), list, count, update, delete
        r_model = Repo(
            id=10,
            forge="github",
            slug="acme/api",
            default_branch="main",
            portal_enabled=False,
            created_at=now,
            updated_at=now,
        )
        repo_c, _ = _make_repo([])
        created = await repo_c.create_repo(forge="github", slug="Acme/Api", portal_enabled=True)
        assert created.slug == "acme/api" and created.portal_enabled is True

        repo_dup, _ = _make_repo([])
        orig_flush = _RecordingSession.flush

        async def _dup_flush(self: _RecordingSession) -> None:
            raise IntegrityError("INSERT", {}, psycopg.errors.UniqueViolation("duplicate key"))

        _RecordingSession.flush = _dup_flush  # type: ignore[method-assign]
        try:
            with pytest.raises(ValueError, match="already exists"):
                await repo_dup.create_repo(forge="github", slug="acme/api")
        finally:
            _RecordingSession.flush = orig_flush  # type: ignore[method-assign]

        from api_index.db.models import repo_poll_state_table

        assert "branch_heads" not in repo_poll_state_table.c

        async def _check_flush(self: _RecordingSession) -> None:
            raise IntegrityError("INSERT", {}, psycopg.errors.CheckViolation("repos_github_app_config_check"))

        _RecordingSession.flush = _check_flush  # type: ignore[method-assign]
        try:
            with pytest.raises(ValueError, match="check constraint") as chk_exc:
                await repo_dup.create_repo(forge="github", slug="acme/bad-check")
            assert "already exists" not in str(chk_exc.value).lower()
        finally:
            _RecordingSession.flush = orig_flush  # type: ignore[method-assign]

        repo_bulk, sess_bulk = _make_repo(
            [
                _FakeResult(one=(r_model, True)),
                _FakeResult(one=(r_model, False)),
                IntegrityError("INSERT", {}, psycopg.errors.CheckViolation("repos_github_app_config_check")),
            ]
        )
        assert await repo_bulk.bulk_upsert_repos([]) == []
        upserted_item, was_created = await repo_bulk.upsert_repo(
            RepoUpsertInput(forge="github", slug="acme/api", portal_enabled=False)
        )
        assert was_created is True and upserted_item.id == 10 and upserted_item.portal_enabled is False
        assert any(
            "ON CONFLICT ON CONSTRAINT repos_forge_slug_key DO UPDATE" in sql and "portal_enabled" in sql
            for sql in sess_bulk.compiled_sql
        )
        # Omitted tracked_branches preserves existing patterns on conflict (auto-syncing single-default repos)
        assert any("CASE WHEN" in sql and "repos.tracked_branches" in sql for sql in sess_bulk.compiled_sql)

        upserted_explicit, was_created_2 = await repo_bulk.upsert_repo(
            RepoUpsertInput(forge="github", slug="acme/api", tracked_branches=("main", "release/*"))
        )
        assert was_created_2 is False and upserted_explicit.id == 10
        assert "CASE WHEN" not in sess_bulk.compiled_sql[-1]
        with pytest.raises(ValueError, match="check constraint"):
            await repo_bulk.bulk_upsert_repos([RepoUpsertInput(forge="github", slug="acme/bad-bulk")])

        joined_row = (r_model, 10, now, "a" * 40, 1, now + timedelta(minutes=5), now)
        undef_tbl = ProgrammingError("SELECT", {}, Exception("relation repo_poll_state does not exist"))
        repo_rd, sess_rd = _make_repo(
            [
                _FakeResult(one_or_none=joined_row),  # get_repo joined
                undef_tbl,  # get_repo fallback trigger
                _FakeResult(scalar=r_model),  # get_repo fallback result
                _FakeResult(one_or_none=joined_row),  # get_repo_by_forge_slug joined
                undef_tbl,  # get_repo_by_forge_slug fallback trigger
                _FakeResult(scalar=r_model),  # get_repo_by_forge_slug fallback result
                _FakeResult(rows=[joined_row]),  # list_repos joined
                undef_tbl,  # list_repos fallback trigger
                _FakeResult(scalars=[r_model]),  # list_repos fallback result
                _FakeResult(scalar=1),  # count_repos
                _FakeResult(scalar=r_model),  # update_repo (PAT)
                _FakeResult(scalar=r_model),  # update_repo (switch to GitHub App env)
                _FakeResult(scalar=r_model),  # update_repo (switch to GitHub App file)
                _FakeResult(scalar=r_model),  # update_repo clear
                _FakeResult(scalar=r_model),  # update_repo CheckViolation
                _FakeResult(scalar=None),  # update_repo missing
                _FakeResult(),  # delete_repo(999) advisory lock
                _FakeResult(rowcount=0),  # delete_repo missing
                _FakeResult(),  # delete_repo(10) advisory lock
                _FakeResult(rowcount=1),  # delete_repo ok
                _FakeResult(rowcount=1),  # cleanup index_jobs
                undef_tbl,  # cleanup snapshots missing (graceful!)
                _FakeResult(rowcount=1),  # cleanup repo_poll_state
            ]
        )
        got_joined = await repo_rd.get_repo(10)
        assert got_joined is not None and got_joined.last_remote_sha == "a" * 40 and got_joined.poll_failure_count == 1
        got_fb = await repo_rd.get_repo(10)
        assert got_fb is not None and got_fb.poll_failure_count == 0
        assert (await repo_rd.get_repo_by_forge_slug("github", "acme/api")) is not None
        assert (await repo_rd.get_repo_by_forge_slug("github", "acme/api")) is not None
        assert await repo_rd.list_repos(repo_ids=[]) == []
        listed_j = await repo_rd.list_repos(enabled_only=True, repo_ids=[10], search="acme")
        assert len(listed_j) == 1 and listed_j[0].last_remote_sha == "a" * 40
        assert len(await repo_rd.list_repos(enabled_only=True, repo_ids=[10], search="acme")) == 1
        assert await repo_rd.count_repos(repo_ids=[]) == 0
        assert await repo_rd.count_repos(enabled_only=True, repo_ids=[10], search="acme") == 1

        # Valid PAT update (mutually exclusive from GitHub App)
        upd_pat = await repo_rd.update_repo(
            10,
            default_branch="dev",
            tracked_branches=["dev", "release/*"],
            clone_url="https://github.com/acme/api.git",
            token_env="GITHUB_TOKEN",
            webhook_secret_env="GITHUB_WEBHOOK_SECRET",
            enabled=False,
            index_enabled=False,
            portal_enabled=True,
            history_depth=100,
            max_snapshots=3,
            poll_interval_seconds=60,
        )
        assert upd_pat.default_branch == "dev" and upd_pat.token_env == "GITHUB_TOKEN"
        assert upd_pat.portal_enabled is True
        assert upd_pat.tracked_branches == ("dev", "release/*")
        # Valid switch PAT -> GitHub App (env)
        upd_app_env = await repo_rd.update_repo(
            10,
            clear_token_env=True,
            github_app_id=101,
            github_app_installation_id=202,
            github_app_private_key_env="GH_APP_KEY",
        )
        assert upd_app_env.token_env is None and upd_app_env.github_app_id == 101
        assert upd_app_env.github_app_private_key_env == "GH_APP_KEY"
        # Valid switch GitHub App (env -> file)
        upd_app_file = await repo_rd.update_repo(
            10,
            clear_github_app_private_key_env=True,
            github_app_private_key_file="/var/run/secrets/eidos-factory/github-app/private-key.pem",
        )
        assert upd_app_file.github_app_private_key_env is None
        assert upd_app_file.github_app_private_key_file == "/var/run/secrets/eidos-factory/github-app/private-key.pem"
        # Clear all optional fields
        clr_r = await repo_rd.update_repo(
            10,
            clear_clone_url=True,
            clear_token_env=True,
            clear_webhook_secret_env=True,
            clear_portal_enabled=True,
            clear_history_depth=True,
            clear_max_snapshots=True,
            clear_poll_interval_seconds=True,
            clear_github_app_id=True,
            clear_github_app_installation_id=True,
            clear_github_app_private_key_env=True,
            clear_github_app_private_key_file=True,
        )
        assert (
            clr_r.clone_url is None
            and clr_r.history_depth is None
            and clr_r.portal_enabled is None
            and clr_r.github_app_id is None
        )

        _RecordingSession.flush = _check_flush  # type: ignore[method-assign]
        try:
            with pytest.raises(ValueError, match="check constraint"):
                await repo_rd.update_repo(10, token_env="GITHUB_TOKEN")
        finally:
            _RecordingSession.flush = orig_flush  # type: ignore[method-assign]
        with pytest.raises(KeyError):
            await repo_rd.update_repo(999, enabled=True)
        assert await repo_rd.delete_repo(999) is False
        delete_sql_start = len(sess_rd.compiled_sql)
        assert await repo_rd.delete_repo(10) is True
        delete_sql = sess_rd.compiled_sql[delete_sql_start:]
        assert delete_sql[0].startswith("SELECT pg_advisory_xact_lock(")
        assert "DELETE FROM repos" in delete_sql[1]
        assert sess_rd.rollbacks == 3
        assert all("branch_heads" not in sql for sql in sess_rd.compiled_sql)

        # SQLSTATE 42P01 is accepted; non-42P01 SQLSTATEs (42703/42883/3F000) and non-relation messages MUST NOT be swallowed
        assert _is_undefined_table_error(
            ProgrammingError("SELECT", {}, psycopg.errors.UndefinedTable('relation "repo_poll_state" does not exist'))
        )
        for non_42p01_exc in (
            psycopg.errors.UndefinedColumn("column repo_poll_state.missing_col does not exist"),
            psycopg.errors.UndefinedFunction("function missing_fn() does not exist"),
            psycopg.errors.InvalidSchemaName('schema "missing_schema" does not exist'),
            Exception("column repo_poll_state.missing_col does not exist"),
            Exception("permission denied for table repo_poll_state"),
        ):
            assert not _is_undefined_table_error(ProgrammingError("SELECT", {}, non_42p01_exc))

        undef_col_err = ProgrammingError(
            "SELECT",
            {},
            psycopg.errors.UndefinedColumn("column repo_poll_state.missing_col does not exist"),
        )
        repo_perm, _ = _make_repo(
            [
                undef_col_err,
                undef_col_err,
                undef_col_err,
                _FakeResult(),  # delete_repo advisory lock
                _FakeResult(rowcount=1),  # delete_repo DELETE FROM repos
                undef_col_err,  # savepoint worker cleanup hits UndefinedColumn -> must re-raise!
            ]
        )
        with pytest.raises(ProgrammingError):
            await repo_perm.get_repo(10)
        with pytest.raises(ProgrammingError):
            await repo_perm.get_repo_by_forge_slug("github", "acme/api")
        with pytest.raises(ProgrammingError):
            await repo_perm.list_repos()
        with pytest.raises(ProgrammingError):
            await repo_perm.delete_repo(10)

        # 4. Snapshots read + branch-scoped + pinned-SHA default_branch tie-break + portal columns + batch helpers
        snap_row: dict[str, Any] = {
            "id": 5,
            "repo_id": 10,
            "commit_sha": "a" * 40,
            "branch": "main",
            "schema_version": "4",
            "embedding_schema_version": "harrier-v1",
            "uncompressed_sha256": "1" * 64,
            "uncompressed_bytes": 100,
            "zstd_object_key": "k.zst",
            "zstd_sha256": "2" * 64,
            "zstd_bytes": 50,
            "gzip_object_key": "k.gz",
            "gzip_sha256": "3" * 64,
            "gzip_bytes": 60,
            "has_embeddings": True,
            "embedding_warning": None,
            "portal_prefix": f"portals/repo-10/{'a' * 40}",
            "portal_built_at": now,
            "portal_warning": None,
            "is_latest": True,
            "built_at": now,
            "build_duration_ms": 10,
        }
        snap_rel_row = {**snap_row, "id": 6, "branch": "release/2.x"}
        repo_sn, sess_sn = _make_repo(
            [
                _FakeResult(mappings_rows=[snap_row]),  # get_snapshot
                _FakeResult(mappings_rows=[snap_row]),  # get_latest_snapshot (default)
                _FakeResult(mappings_rows=[snap_rel_row]),  # get_latest_snapshot (explicit branch)
                _FakeResult(mappings_rows=[snap_row]),  # get_latest_snapshot (schema_version="4")
                _FakeResult(
                    mappings_rows=[snap_row]
                ),  # get_snapshot_by_sha (omitted branch -> default_branch tie-break)
                _FakeResult(mappings_rows=[snap_rel_row]),  # get_snapshot_by_sha (explicit branch)
                _FakeResult(mappings_rows=[snap_row]),  # list_snapshots
                _FakeResult(scalar=1),  # count_indexed_repos
                _FakeResult(mappings_rows=[snap_row]),  # get_latest_snapshots_for_repos
                _FakeResult(mappings_rows=[snap_row, snap_rel_row]),  # get_branch_latest_snapshots_for_repos
                _FakeResult(mappings_rows=[snap_row]),  # list_snapshots_for_repos uniform high clamp
                _FakeResult(mappings_rows=[snap_row]),  # list_snapshots_for_repos uniform override
                _FakeResult(mappings_rows=[snap_row]),  # list_snapshots_for_repos sparse CASE + low clamp
                _FakeResult(mappings_rows=[snap_row]),  # list_snapshots_for_repos modal grouped CASE + exclude
                _FakeResult(rows=[(10, 2)]),  # count_snapshots_for_repos
            ]
        )
        got_snap = await repo_sn.get_snapshot(5)
        assert got_snap is not None
        assert got_snap.portal_prefix == f"portals/repo-10/{'a' * 40}"
        assert got_snap.portal_built_at == now
        assert got_snap.portal_warning is None
        assert (await repo_sn.get_latest_snapshot(10)) is not None
        rel_latest = await repo_sn.get_latest_snapshot(10, branch="release/2.x")
        assert rel_latest is not None and rel_latest.branch == "release/2.x"
        assert "snapshots.branch =" in sess_sn.compiled_sql[2]

        sql_before_latest_sv = len(sess_sn.compiled_sql)
        assert (await repo_sn.get_latest_snapshot(10, schema_version="4")) is not None
        latest_sv_sql = sess_sn.compiled_sql[sql_before_latest_sv]
        latest_sv_params = sess_sn.compiled_params[sql_before_latest_sv]
        assert "snapshots.schema_version =" in latest_sv_sql
        assert "ORDER BY snapshots.is_latest DESC, snapshots.built_at DESC, snapshots.id DESC" in latest_sv_sql
        assert latest_sv_params["repo_id_1"] == 10
        assert latest_sv_params["schema_version_1"] == "4"
        assert latest_sv_params["param_1"] == 1

        sql_before_by_sha = len(sess_sn.compiled_sql)
        assert (
            await repo_sn.get_snapshot_by_sha(10, "a" * 40, schema_version="4", embedding_schema_version="harrier-v1")
        ) is not None
        by_sha_sql = sess_sn.compiled_sql[sql_before_by_sha]
        assert "LEFT OUTER JOIN repos" in by_sha_sql
        assert "CASE WHEN (snapshots.branch = repos.default_branch)" in by_sha_sql
        assert "snapshots.is_latest DESC, snapshots.built_at DESC, snapshots.id DESC" in by_sha_sql

        sql_before_pinned_rel = len(sess_sn.compiled_sql)
        pinned_rel = await repo_sn.get_snapshot_by_sha(10, "a" * 40, branch="release/2.x")
        assert pinned_rel is not None and pinned_rel.branch == "release/2.x"
        assert "snapshots.branch =" in sess_sn.compiled_sql[sql_before_pinned_rel]
        assert (
            "ORDER BY snapshots.is_latest DESC, snapshots.built_at DESC, snapshots.id DESC"
            in sess_sn.compiled_sql[sql_before_pinned_rel]
        )

        assert len(await repo_sn.list_snapshots(10)) == 1
        assert await repo_sn.count_indexed_repos() == 1
        assert await repo_sn.get_latest_snapshots_for_repos([]) == {}
        assert (await repo_sn.get_latest_snapshots_for_repos([10]))[10].id == 5
        assert await repo_sn.get_branch_latest_snapshots_for_repos([]) == {}
        branch_map = await repo_sn.get_branch_latest_snapshots_for_repos([10])
        assert [s.branch for s in branch_map[10]] == ["main", "release/2.x"]
        assert await repo_sn.list_snapshots_for_repos([]) == {}

        # Uniform default_limit=999 clamps to 100 with zero limit CASE and zero NOT IN
        sql_before_uniform = len(sess_sn.compiled_sql)
        uniform_snaps = await repo_sn.list_snapshots_for_repos([10, 11], default_limit=999)
        assert len(uniform_snaps[10]) == 1 and uniform_snaps[11] == []
        uniform_sql = sess_sn.compiled_sql[sql_before_uniform]
        uniform_params = sess_sn.compiled_params[sql_before_uniform]
        assert "row_number() OVER (PARTITION BY snapshots.repo_id" in uniform_sql
        assert "snapshots.is_latest DESC, CASE WHEN (snapshots.branch = repos.default_branch)" in uniform_sql
        assert "snapshots.built_at DESC, snapshots.id DESC" in uniform_sql
        assert (
            "ORDER BY ranked_snapshots.repo_id ASC, ranked_snapshots.built_at DESC, ranked_snapshots.id DESC"
            in uniform_sql
        )
        assert "CASE WHEN (ranked_snapshots.repo_id IN" not in uniform_sql
        assert "NOT IN" not in uniform_sql
        assert uniform_params["repo_id_1"] == [10, 11]
        assert 100 in uniform_params.values()
        assert 999 not in uniform_params.values()

        # Uniform override page (all repos overridden to 12) emits zero limit CASE and binds 12
        sql_before_uniform_ovr = len(sess_sn.compiled_sql)
        await repo_sn.list_snapshots_for_repos([10, 11], max_per_repo={10: 12, 11: 12}, default_limit=5)
        uniform_ovr_sql = sess_sn.compiled_sql[sql_before_uniform_ovr]
        uniform_ovr_params = sess_sn.compiled_params[sql_before_uniform_ovr]
        assert "CASE WHEN (ranked_snapshots.repo_id IN" not in uniform_ovr_sql
        assert uniform_ovr_params["repo_id_1"] == [10, 11]
        assert 12 in uniform_ovr_params.values()
        assert 5 not in uniform_ovr_params.values()

        # Sparse CASE override with low clamping (0 -> 1) and default modal limit 5 as ELSE
        sql_before_override = len(sess_sn.compiled_sql)
        override_snaps = await repo_sn.list_snapshots_for_repos(
            [10, 11],
            max_per_repo={10: 0, 11: 5},
            default_limit=5,
        )
        assert len(override_snaps[10]) == 1 and override_snaps[11] == []
        override_sql = sess_sn.compiled_sql[sql_before_override]
        override_params = sess_sn.compiled_params[sql_before_override]
        assert "CASE WHEN (ranked_snapshots.repo_id IN" in override_sql
        assert override_sql.split(") AS ranked_snapshots", maxsplit=1)[1].count("WHEN") == 1
        assert override_params["repo_id_1"] == [10, 11]
        assert override_params["repo_id_2"] == [10]
        assert override_params["param_1"] == 1
        assert override_params["param_2"] == 0
        assert override_params["param_3"] == 1
        assert override_params["param_4"] == 5

        # Grouped CASE using modal non-default limit (10) as ELSE + pre-ranking exclude_snapshot_ids
        sql_before_grouped = len(sess_sn.compiled_sql)
        await repo_sn.list_snapshots_for_repos(
            [10, 11, 12, 13, 14],
            max_per_repo={10: 2, 11: 2, 12: 10, 13: 10, 14: 10},
            default_limit=5,
            exclude_snapshot_ids=(99, 42, 42),
        )
        grouped_sql = sess_sn.compiled_sql[sql_before_grouped]
        grouped_params = sess_sn.compiled_params[sql_before_grouped]
        subquery_part, outer_part = grouped_sql.split(") AS ranked_snapshots", maxsplit=1)
        assert "snapshots.id NOT IN" in subquery_part
        assert "NOT IN" not in outer_part
        assert outer_part.count("WHEN") == 1
        assert grouped_params["repo_id_1"] == [10, 11, 12, 13, 14]
        assert grouped_params["id_1"] == [42, 99]
        assert grouped_params["repo_id_2"] == [10, 11]
        assert grouped_params["param_3"] == 2
        assert grouped_params["param_4"] == 10
        assert 5 not in grouped_params.values()

        assert await repo_sn.count_snapshots_for_repos([]) == {}
        assert await repo_sn.count_snapshots_for_repos([10, 11]) == {10: 2, 11: 0}

        # 5. Jobs: enqueue (pure-SQL enqueue_index_job_in_session), get, list, get_active_jobs_for_repos, retry, cancel, get_queue_stats
        j_queued_row: dict[str, Any] = {
            "id": 21,
            "repo_id": 10,
            "requested_sha": "a" * 40,
            "branch": "main",
            "trigger_source": "admin",
            "status": "queued",
            "priority": 50,
            "attempts": 0,
            "max_attempts": 3,
            "run_after": now,
            "worker_id": None,
            "lease_expires_at": None,
            "started_at": None,
            "finished_at": None,
            "snapshot_id": None,
            "error_message": None,
            "created_at": now,
            "updated_at": now,
        }
        j_running_rel = {**j_queued_row, "id": 23, "branch": "release/2.x", "status": "running", "worker_id": "w-1"}
        j_failed_row = {**j_queued_row, "id": 22, "status": "failed", "attempts": 3}
        j_cancelled_row = {**j_queued_row, "status": "cancelled", "error_message": "stop", "finished_at": now}
        repo_jb, sess_jb = _make_repo(
            [
                _FakeResult(),  # advisory lock
                _FakeResult(scalar="main"),  # repo default_branch lookup
                _FakeResult(mappings_rows=[j_queued_row]),  # ON CONFLICT RETURNING
                _FakeResult(mappings_rows=[j_queued_row]),  # get_job
                _FakeResult(mappings_rows=[j_queued_row]),  # list_jobs
                _FakeResult(mappings_rows=[j_running_rel, j_queued_row]),  # get_active_jobs_for_repos
                _FakeResult(one_or_none=None),  # retry missing
                _FakeResult(mappings_rows=[j_queued_row]),  # retry conflict
                _FakeResult(mappings_rows=[j_failed_row]),  # retry ok -> get_job
                _FakeResult(),  # enqueue lock
                _FakeResult(scalar="main"),  # enqueue repo branch
                _FakeResult(mappings_rows=[j_queued_row]),  # enqueue returning
                _FakeResult(scalar=None),  # cancel missing
                _FakeResult(scalar=10),  # cancel conflict repo_id
                _FakeResult(),  # cancel lock
                _FakeResult(mappings_rows=[j_failed_row]),  # cancel conflict row
                _FakeResult(scalar=10),  # cancel ok repo_id
                _FakeResult(),  # cancel lock
                _FakeResult(mappings_rows=[j_queued_row]),  # cancel ok row
                _FakeResult(mappings_rows=[j_cancelled_row]),  # cancel update returning
                _FakeResult(scalar=3),  # stats repos_total
                _FakeResult(scalar=2),  # stats repos_enabled
                _FakeResult(scalar=5),  # stats snapshots_total
                _FakeResult(scalar=1),  # stats active_tokens
                _FakeResult(rows=[("queued", 1), ("failed", 2)]),  # stats jobs group_by
            ]
        )
        enq = await repo_jb.enqueue_job(10, requested_sha="a" * 40)
        assert enq.id == 21
        assert any("ON CONFLICT (repo_id, branch)" in sql for sql in sess_jb.compiled_sql)
        assert (await repo_jb.get_job(21)) is not None
        assert len(await repo_jb.list_jobs(repo_id=10, status="queued")) == 1
        assert await repo_jb.get_active_jobs_for_repos([]) == {}
        active_by_repo = await repo_jb.get_active_jobs_for_repos([10])
        assert [j.id for j in active_by_repo[10]] == [23, 21]
        assert "index_jobs.repo_id IN" in sess_jb.compiled_sql[5]
        with pytest.raises(KeyError):
            await repo_jb.retry_job(999)
        with pytest.raises(JobStateConflictError):
            await repo_jb.retry_job(21)
        retried = await repo_jb.retry_job(22)
        assert retried.id == 21
        with pytest.raises(KeyError):
            await repo_jb.cancel_job(999)
        with pytest.raises(JobStateConflictError):
            await repo_jb.cancel_job(22)
        cancelled = await repo_jb.cancel_job(21, reason="stop")
        assert cancelled.status == "cancelled"
        stats = await repo_jb.get_queue_stats()
        assert stats.repos_total == 3 and stats.jobs_queued == 1 and stats.jobs_failed == 2

        # 6. API Tokens & Audit Events
        _, pref, thash = generate_api_token("read")
        tok_m = ApiToken(
            id=1,
            name="ci",
            token_prefix=pref,
            token_hash=thash,
            role="read",
            scope_mode="selected_repos",
            created_by="ops",
            created_at=now,
        )
        repo_tok, _ = _make_repo(
            [
                _FakeResult(scalars=[10]),
                _FakeResult(scalars=[]),
                _FakeResult(scalar=tok_m),
                _FakeResult(rows=[(1, 10)]),
                _FakeResult(scalar=None),
                _FakeResult(scalar=tok_m),
                _FakeResult(rows=[(1, 10)]),
                _FakeResult(scalar=None),
                _FakeResult(scalars=[tok_m]),
                _FakeResult(rows=[(1, 10)]),
                _FakeResult(scalar=tok_m),
                _FakeResult(rows=[(1, 10)]),
                _FakeResult(scalar=None),
                _FakeResult(),
            ]
        )
        with pytest.raises(ValueError, match="empty"):
            await repo_tok.create_api_token(name="  ", token_prefix=pref, token_hash=thash, role="read")
        t_rec = await repo_tok.create_api_token(
            name="ci",
            token_prefix=pref,
            token_hash=thash,
            role="read",
            scope_mode="selected_repos",
            repo_ids=[10],
        )
        assert t_rec.repo_ids == (10,)
        with pytest.raises(KeyError):
            await repo_tok.create_api_token(
                name="missing-repo",
                token_prefix=pref,
                token_hash=thash,
                role="read",
                scope_mode="selected_repos",
                repo_ids=[999],
            )
        assert (await repo_tok.get_api_token(1)) is not None
        assert (await repo_tok.get_api_token(999)) is None
        assert (await repo_tok.get_api_token_by_hash(thash)) is not None
        assert (await repo_tok.get_api_token_by_hash("0" * 64)) is None
        assert len(await repo_tok.list_api_tokens(include_revoked=False)) == 1
        rev = await repo_tok.revoke_api_token(1)
        assert rev is not None and rev.revoked_at is not None
        assert (await repo_tok.revoke_api_token(999)) is None
        await repo_tok.touch_token_last_used(1, used_at=now)

        ev_m = AuditEvent(
            id=1, actor="ops", action="repo.create", target_type="repo", target_id="10", details={}, created_at=now
        )
        repo_aud, _ = _make_repo([_FakeResult(scalars=[ev_m])])
        appended = await repo_aud.append_audit_event(
            actor="ops", action="repo.create", target_type="repo", target_id="10"
        )
        assert appended.action == "repo.create"
        assert len(await repo_aud.list_audit_events(target_type="repo", action="repo.create")) == 1

        # 7. Discovery Sources SQL paths (create, duplicate, get, list, update+clear, request_sync, delete)
        ds_m = DiscoverySource(
            id=1,
            forge="github",
            org_or_group="acme",
            api_base_url="https://ghe.acme.internal/api/v3",
            token_env="GITHUB_TOKEN",
            webhook_secret_env="GITHUB_WEBHOOK_SECRET",
            require_eidos_dir=True,
            topic_filter=["eidos"],
            include_regex="^acme/",
            exclude_regex="-old$",
            default_index_enabled=True,
            auto_provision_webhook=True,
            sync_interval_seconds=3600,
            enabled=True,
            next_sync_at=now,
            created_at=now,
            updated_at=now,
        )
        repo_ds_create, _ = _make_repo([])
        created_ds = await repo_ds_create.create_discovery_source(
            forge="github",
            org_or_group="Acme",
            api_base_url="https://ghe.acme.internal/api/v3",
            token_env="GITHUB_TOKEN",
            webhook_secret_env="GITHUB_WEBHOOK_SECRET",
            topic_filter=["eidos"],
            include_regex="^acme/",
            exclude_regex="-old$",
            auto_provision_webhook=True,
        )
        assert created_ds.org_or_group == "acme"

        repo_ds_dup, _ = _make_repo([])
        _RecordingSession.flush = _dup_flush  # type: ignore[method-assign]
        try:
            with pytest.raises(ValueError, match="already exists"):
                await repo_ds_dup.create_discovery_source(forge="github", org_or_group="acme")
        finally:
            _RecordingSession.flush = orig_flush  # type: ignore[method-assign]

        repo_ds, _ = _make_repo(
            [
                _FakeResult(scalar=ds_m),  # get_discovery_source
                _FakeResult(scalar=None),  # get_discovery_source missing
                _FakeResult(scalars=[ds_m]),  # list_discovery_sources
                _FakeResult(scalar=ds_m),  # update_discovery_source set
                _FakeResult(scalar=ds_m),  # update_discovery_source clear
                _FakeResult(scalar=None),  # update_discovery_source missing
                _FakeResult(scalar=ds_m),  # request_discovery_source_sync
                _FakeResult(scalar=None),  # request_discovery_source_sync missing
                _FakeResult(rowcount=1),  # delete_discovery_source
                _FakeResult(rowcount=0),  # delete_discovery_source missing
            ]
        )
        assert (await repo_ds.get_discovery_source(1)) is not None
        assert (await repo_ds.get_discovery_source(999)) is None
        assert len(await repo_ds.list_discovery_sources(forge="github", enabled_only=True)) == 1
        upd_ds = await repo_ds.update_discovery_source(
            1,
            api_base_url="https://api.github.com",
            token_env="GITHUB_TOKEN",
            webhook_secret_env="GITHUB_WEBHOOK_SECRET",
            require_eidos_dir=False,
            topic_filter=["backend"],
            include_regex="^acme/svc-",
            exclude_regex="-deprecated$",
            default_index_enabled=False,
            auto_provision_webhook=False,
            sync_interval_seconds=1800,
            enabled=True,
        )
        assert upd_ds.sync_interval_seconds == 1800
        clr_ds = await repo_ds.update_discovery_source(
            1,
            clear_api_base_url=True,
            clear_token_env=True,
            clear_webhook_secret_env=True,
            clear_include_regex=True,
            clear_exclude_regex=True,
            topic_filter=[],
        )
        assert clr_ds.api_base_url is None and clr_ds.include_regex is None and clr_ds.topic_filter == ()
        with pytest.raises(KeyError):
            await repo_ds.update_discovery_source(999, enabled=False)
        req_ds = await repo_ds.request_discovery_source_sync(1)
        assert req_ds.sync_requested_at is not None
        with pytest.raises(KeyError):
            await repo_ds.request_discovery_source_sync(999)
        assert await repo_ds.delete_discovery_source(1) is True
        assert await repo_ds.delete_discovery_source(999) is False

        # 8. Wave 1 SQL paths: H3 filters/counts/slug batching, M2 branch+schema_version, M3 42P01 across all
        # cross-service snapshot/job queries, M5 transaction(), M6 deterministic bulk_upsert sort + narrowed token errors.
        r_a = Repo(id=1, forge="github", slug="acme/aaa", default_branch="main", created_at=now, updated_at=now)
        r_z = Repo(id=2, forge="github", slug="acme/zzz", default_branch="main", created_at=now, updated_at=now)

        # M6: bulk_upsert_repos sorts inputs deterministically by (slug, forge) before SQL while preserving caller order!
        repo_sort, sess_sort = _make_repo([_FakeResult(one=(r_a, True)), _FakeResult(one=(r_z, False))])
        sorted_out = await repo_sort.bulk_upsert_repos(
            [
                RepoUpsertInput(forge="github", slug="acme/zzz"),
                RepoUpsertInput(forge="github", slug="acme/aaa"),
            ]
        )
        assert [r.slug for r, _ in sorted_out] == ["acme/zzz", "acme/aaa"]
        assert [is_new for _, is_new in sorted_out] == [False, True]
        assert sess_sort.compiled_params[0]["slug"] == "acme/aaa"
        assert sess_sort.compiled_params[1]["slug"] == "acme/zzz"

        # M6: create_api_token narrows IntegrityError by SQLSTATE (23505 -> duplicate, 23503 -> KeyError, 23514 -> check, else re-raise)
        for pg_err, expected_exc, match_str in (
            (psycopg.errors.UniqueViolation("duplicate token hash"), ValueError, "already exists"),
            (psycopg.errors.ForeignKeyViolation("missing repo fk"), KeyError, "not found"),
            (psycopg.errors.CheckViolation("api_tokens_role_check"), ValueError, "check constraint"),
        ):
            repo_ie, _ = _make_repo([])

            async def _raise_ie(self: _RecordingSession, _err: BaseException = pg_err) -> None:
                raise IntegrityError("INSERT", {}, _err)

            _RecordingSession.flush = _raise_ie  # type: ignore[method-assign]
            try:
                with pytest.raises(expected_exc, match=match_str):
                    await repo_ie.create_api_token(name="tok", token_prefix=pref, token_hash=thash, role="read")
            finally:
                _RecordingSession.flush = orig_flush  # type: ignore[method-assign]

        repo_ie_other, _ = _make_repo([])

        async def _raise_not_null(self: _RecordingSession) -> None:
            raise IntegrityError("INSERT", {}, psycopg.errors.NotNullViolation("null value in column name"))

        _RecordingSession.flush = _raise_not_null  # type: ignore[method-assign]
        try:
            with pytest.raises(IntegrityError):
                await repo_ie_other.create_api_token(name="tok", token_prefix=pref, token_hash=thash, role="read")
        finally:
            _RecordingSession.flush = orig_flush  # type: ignore[method-assign]

        # H3: SQL filters/counts & get_repo_slugs_by_ids + M2 branch/schema_version on list_snapshots_for_repos
        repo_h3, sess_h3 = _make_repo(
            [
                _FakeResult(rows=[(r_a, None, None, None, None, None, None)]),  # list_repos(forge=, enabled=False)
                _FakeResult(scalar=1),  # count_repos(forge=, enabled=False)
                _FakeResult(rows=[(1, "acme/aaa"), (2, "acme/zzz")]),  # get_repo_slugs_by_ids
                _FakeResult(scalar=4),  # count_jobs
                _FakeResult(scalar=2),  # count_api_tokens(include_revoked=False)
                _FakeResult(scalars=[ev_m]),  # list_audit_events(actor="OPS")
                _FakeResult(scalar=3),  # count_audit_events(actor="OPS", target_type="repo", action="repo.create")
                _FakeResult(scalar=1),  # count_forge_credentials
                _FakeResult(scalar=2),  # count_discovery_sources
                _FakeResult(mappings_rows=[snap_row]),  # list_snapshots_for_repos(branch="main", schema_version="4")
            ]
        )
        assert len(await repo_h3.list_repos(forge="github", enabled=False)) == 1
        assert "repos.forge =" in sess_h3.compiled_sql[0] and "repos.enabled IS false" in sess_h3.compiled_sql[0]
        assert await repo_h3.count_repos(forge="github", enabled=False) == 1
        assert await repo_h3.get_repo_slugs_by_ids([]) == {}
        assert await repo_h3.get_repo_slugs_by_ids([1, 2]) == {1: "acme/aaa", 2: "acme/zzz"}
        assert await repo_h3.count_jobs(repo_id=1, status="queued") == 4
        assert await repo_h3.count_api_tokens(include_revoked=False) == 2
        assert len(await repo_h3.list_audit_events(actor="OPS")) == 1
        assert "ILIKE" in sess_h3.compiled_sql[5] and "audit_events.actor" in sess_h3.compiled_sql[5]
        assert await repo_h3.count_audit_events(actor="OPS", target_type="repo", action="repo.create") == 3
        assert await repo_h3.count_forge_credentials(forge="github", auth_kind="pat") == 1
        assert await repo_h3.count_discovery_sources(forge="github", enabled_only=True) == 2
        snaps_m2 = await repo_h3.list_snapshots_for_repos([10], branch="main", schema_version="4")
        assert len(snaps_m2[10]) == 1
        assert "snapshots.branch =" in sess_h3.compiled_sql[-1]
        assert "snapshots.schema_version =" in sess_h3.compiled_sql[-1]

        # M5: transaction() shares session across nested calls and rolls back on error
        repo_tx, _ = _make_repo([_FakeResult(scalar=1), _FakeResult(scalar=1)])
        async with repo_tx.transaction():
            assert repo_tx._tx_session.get() is not None
            async with repo_tx.transaction():
                assert await repo_tx.count_repos() == 1
        assert repo_tx._tx_session.get() is None

        # M3: 42P01 (UndefinedTable) gracefully returns empty/None/0 across ALL cross-service snapshot/job read methods
        pg_42p01 = ProgrammingError("SELECT", {}, psycopg.errors.UndefinedTable('relation "snapshots" does not exist'))
        repo_42p01, _ = _make_repo(
            [
                pg_42p01,  # get_snapshot
                pg_42p01,  # get_latest_snapshot
                pg_42p01,  # get_snapshot_by_sha
                pg_42p01,  # list_snapshots
                pg_42p01,  # count_indexed_repos
                pg_42p01,  # get_latest_snapshots_for_repos
                pg_42p01,  # get_branch_latest_snapshots_for_repos
                pg_42p01,  # list_snapshots_for_repos
                pg_42p01,  # count_snapshots_for_repos
                pg_42p01,  # get_job
                pg_42p01,  # list_jobs
                pg_42p01,  # count_jobs
                pg_42p01,  # get_active_jobs_for_repos
                pg_42p01,  # cancel_job -> KeyError
                _FakeResult(scalar=2),  # get_queue_stats: repos_total
                _FakeResult(scalar=1),  # get_queue_stats: repos_enabled
                pg_42p01,  # get_queue_stats: snapshots missing
                _FakeResult(scalar=3),  # get_queue_stats: active_tokens
                pg_42p01,  # get_queue_stats: index_jobs missing
            ]
        )
        assert await repo_42p01.get_snapshot(1) is None
        assert await repo_42p01.get_latest_snapshot(10) is None
        assert await repo_42p01.get_snapshot_by_sha(10, "a" * 40) is None
        assert await repo_42p01.list_snapshots(10) == []
        assert await repo_42p01.count_indexed_repos() == 0
        assert await repo_42p01.get_latest_snapshots_for_repos([10]) == {}
        assert await repo_42p01.get_branch_latest_snapshots_for_repos([10]) == {10: []}
        assert await repo_42p01.list_snapshots_for_repos([10]) == {10: []}
        assert await repo_42p01.count_snapshots_for_repos([10]) == {10: 0}
        assert await repo_42p01.get_job(1) is None
        assert await repo_42p01.list_jobs() == []
        assert await repo_42p01.count_jobs() == 0
        assert await repo_42p01.get_active_jobs_for_repos([10]) == {10: []}
        with pytest.raises(KeyError):
            await repo_42p01.cancel_job(1)
        stats_42p01 = await repo_42p01.get_queue_stats()
        assert stats_42p01.repos_total == 2 and stats_42p01.active_tokens == 3
        assert stats_42p01.snapshots_total == 0 and stats_42p01.jobs_queued == 0

        # Non-42P01 ProgrammingError MUST NOT be swallowed by worker-table queries
        repo_re_raise, _ = _make_repo([undef_col_err, undef_col_err])
        with pytest.raises(ProgrammingError):
            await repo_re_raise.list_snapshots(10)
        with pytest.raises(ProgrammingError):
            await repo_re_raise.list_jobs()

        # 9. Forge Credentials SQL paths (create, dup/check errors, get, list, usage_counts, by_ids, update, delete)
        cred_m = ForgeCredential(
            id=7,
            name="gh-pat",
            forge="github",
            auth_kind="pat",
            api_base_url="https://api.github.com",
            token_env="GITHUB_TOKEN",
            created_at=now,
            updated_at=now,
        )
        repo_fc_create, _ = _make_repo([])
        created_fc = await repo_fc_create.create_forge_credential(
            name="gh-pat",
            forge="github",
            auth_kind="pat",
            api_base_url="https://api.github.com",
            token_env="GITHUB_TOKEN",
        )
        assert created_fc.name == "gh-pat" and created_fc.token_env == "GITHUB_TOKEN"

        for fc_err, match_pat in (
            (psycopg.errors.UniqueViolation("dup"), "already exists"),
            (psycopg.errors.CheckViolation("forge_credentials_config_check"), "check constraint"),
        ):
            repo_fc_err, _ = _make_repo([])

            async def _raise_fc(self: _RecordingSession, _e: BaseException = fc_err) -> None:
                raise IntegrityError("INSERT", {}, _e)

            _RecordingSession.flush = _raise_fc  # type: ignore[method-assign]
            try:
                with pytest.raises(ValueError, match=match_pat):
                    await repo_fc_err.create_forge_credential(
                        name="gh-pat", forge="github", auth_kind="pat", token_env="GITHUB_TOKEN"
                    )
            finally:
                _RecordingSession.flush = orig_flush  # type: ignore[method-assign]

        repo_fc, _ = _make_repo(
            [
                _FakeResult(scalar=cred_m),  # get_forge_credential
                _FakeResult(scalar=None),  # get_forge_credential missing
                _FakeResult(scalars=[cred_m]),  # list_forge_credentials
                _FakeResult(rows=[(7, 2)]),  # usage_counts repos
                _FakeResult(rows=[(7, 1)]),  # usage_counts sources
                _FakeResult(scalars=[cred_m]),  # get_forge_credentials_by_ids
                _FakeResult(scalar=cred_m),  # update_forge_credential
                _FakeResult(scalar=None),  # update_forge_credential missing
                _FakeResult(scalar=None),  # delete_forge_credential missing
                _FakeResult(scalar=cred_m),  # delete_forge_credential in-use row
                _FakeResult(scalar=1),  # delete_forge_credential repos count
                _FakeResult(scalar=0),  # delete_forge_credential sources count
                _FakeResult(scalar=cred_m),  # delete_forge_credential ok row
                _FakeResult(scalar=0),  # delete_forge_credential repos count
                _FakeResult(scalar=0),  # delete_forge_credential sources count
                _FakeResult(rowcount=1),  # delete_forge_credential DELETE
            ]
        )
        assert (await repo_fc.get_forge_credential(7)) is not None
        assert (await repo_fc.get_forge_credential(999)) is None
        assert len(await repo_fc.list_forge_credentials(forge="github", auth_kind="pat")) == 1
        assert await repo_fc.get_forge_credential_usage_counts([]) == {}
        assert await repo_fc.get_forge_credential_usage_counts([7, 8]) == {7: (2, 1), 8: (0, 0)}
        assert await repo_fc.get_forge_credentials_by_ids([]) == {}
        assert (await repo_fc.get_forge_credentials_by_ids([7]))[7].name == "gh-pat"
        upd_fc = await repo_fc.update_forge_credential(
            7,
            name="gh-pat-renamed",
            clear_api_base_url=True,
            token_env="GITHUB_TOKEN",
        )
        assert upd_fc.name == "gh-pat-renamed" and upd_fc.api_base_url is None
        with pytest.raises(KeyError):
            await repo_fc.update_forge_credential(999, name="missing")
        assert await repo_fc.delete_forge_credential(999) is False
        with pytest.raises(CredentialInUseError):
            await repo_fc.delete_forge_credential(7)
        assert await repo_fc.delete_forge_credential(7) is True

    asyncio.run(_run())


_TEST_DB_URL = os.environ.get("EIDOS_FACTORY_TEST_DATABASE_URL", "").strip()


@pytest.mark.postgres
@pytest.mark.skipif(
    not _TEST_DB_URL,
    reason="Set EIDOS_FACTORY_TEST_DATABASE_URL to run live PostgreSQL 18 integration tests.",
)
def test_live_postgres_api_index_repository_roundtrip() -> None:
    """Exercise PostgresApiIndexRepository end-to-end against live PostgreSQL 18 including multi-branch queries."""
    assert _TEST_DB_URL
    run_upgrade("head", database_url=_TEST_DB_URL)
    run_downgrade("base", database_url=_TEST_DB_URL)
    run_upgrade("head", database_url=_TEST_DB_URL)

    async def _exercise() -> None:
        engine = create_async_db_engine(_TEST_DB_URL)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "TRUNCATE TABLE snapshots, audit_events, api_token_repos, api_tokens, repos, discovery_sources "
                        "RESTART IDENTITY CASCADE"
                    )
                )
            repo = PostgresApiIndexRepository(engine)
            assert await repo.check_health() is True

            # server_settings.portal_enabled defaults False on first seed, toggles True, and toggles back False
            seeded_settings = await seed_server_defaults(engine)
            assert seeded_settings.portal_enabled is False
            initial_settings = await repo.get_server_settings()
            assert initial_settings is not None and initial_settings.portal_enabled is False
            settings = await repo.update_server_settings(default_history_depth=600, portal_enabled=True)
            assert settings.default_history_depth == 600 and settings.portal_enabled is True
            reloaded_settings = await repo.get_server_settings()
            assert reloaded_settings is not None and reloaded_settings.portal_enabled is True
            settings_off = await repo.update_server_settings(portal_enabled=False)
            assert settings_off.portal_enabled is False

            # repos.portal_enabled create, bulk_upsert, update, and clear to NULL
            created_portal_repo = await repo.create_repo(
                forge="github",
                slug="api-live/portal-direct",
                portal_enabled=True,
            )
            assert created_portal_repo.portal_enabled is True

            items = [
                RepoUpsertInput(
                    forge="github",
                    slug=f"api-live/r-{i:03d}",
                    portal_enabled=True if i == 0 else (False if i == 1 else None),
                    tracked_branches=("main", "release/*") if i == 0 else None,
                )
                for i in range(10)
            ]
            upserted = await repo.bulk_upsert_repos(items)
            assert len(upserted) == 10 and all(is_new for _, is_new in upserted)
            assert upserted[0][0].portal_enabled is True
            assert upserted[1][0].portal_enabled is False
            assert upserted[2][0].portal_enabled is None
            assert await repo.count_repos() == 11

            # bulk_upsert conflict updates portal_enabled cleanly (True -> False)
            re_upserted = await repo.bulk_upsert_repos(
                [RepoUpsertInput(forge="github", slug="api-live/r-000", portal_enabled=False)]
            )
            assert re_upserted[0][1] is False and re_upserted[0][0].portal_enabled is False

            # Live PG GitHub App create (env & file), update, bulk-upsert, clear, and CheckViolation rejections
            gh_file = await repo.create_repo(
                forge="github",
                slug="api-live/gh-app-file",
                github_app_id=101,
                github_app_installation_id=202,
                github_app_private_key_file="/var/run/secrets/eidos-factory/github-app/private-key.pem",
            )
            assert gh_file.github_app_id == 101 and gh_file.github_app_installation_id == 202
            assert gh_file.github_app_private_key_file == "/var/run/secrets/eidos-factory/github-app/private-key.pem"
            assert gh_file.github_app_private_key_env is None

            gh_switched = await repo.update_repo(
                gh_file.id,
                clear_github_app_private_key_file=True,
                github_app_private_key_env="GH_APP_KEY",
            )
            assert gh_switched.github_app_private_key_file is None
            assert gh_switched.github_app_private_key_env == "GH_APP_KEY"

            gh_cleared = await repo.update_repo(
                gh_file.id,
                clear_github_app_id=True,
                clear_github_app_installation_id=True,
                clear_github_app_private_key_env=True,
                token_env="GITHUB_TOKEN",
            )
            assert gh_cleared.github_app_id is None and gh_cleared.token_env == "GITHUB_TOKEN"

            bulk_gh = await repo.bulk_upsert_repos(
                [
                    RepoUpsertInput(
                        forge="github",
                        slug="api-live/gh-app-file",
                        github_app_id=303,
                        github_app_installation_id=404,
                        github_app_private_key_env="GH_APP_KEY_2",
                    ),
                    RepoUpsertInput(
                        forge="github",
                        slug="api-live/gh-app-new",
                        github_app_id=505,
                        github_app_installation_id=606,
                        github_app_private_key_file="/var/run/secrets/eidos-factory/github-app/key2.pem",
                    ),
                ]
            )
            assert bulk_gh[0][1] is False and bulk_gh[0][0].github_app_id == 303 and bulk_gh[0][0].token_env is None
            assert bulk_gh[1][1] is True and bulk_gh[1][0].github_app_id == 505

            # Live PG CheckViolation rejections translate cleanly to ValueError (never "already exists")
            with pytest.raises(ValueError, match="check constraint") as chk_create:
                await repo.create_repo(
                    forge="github",
                    slug="api-live/chk-both",
                    github_app_id=101,
                    github_app_installation_id=202,
                    github_app_private_key_env="GH_APP_KEY",
                    github_app_private_key_file="/var/run/secrets/eidos-factory/github-app/private-key.pem",
                )
            assert "already exists" not in str(chk_create.value).lower()

            with pytest.raises(ValueError, match="check constraint"):
                await repo.update_repo(gh_file.id, token_env="GITHUB_TOKEN")

            with pytest.raises(ValueError, match="check constraint"):
                await repo.bulk_upsert_repos(
                    [
                        RepoUpsertInput(
                            forge="github",
                            slug="api-live/chk-bulk-blank",
                            github_app_id=101,
                            github_app_installation_id=202,
                            github_app_private_key_file="   ",
                        )
                    ]
                )

            # Duplicate UniqueViolation still raises ValueError matching "already exists"
            with pytest.raises(ValueError, match="already exists"):
                await repo.create_repo(forge="github", slug="api-live/gh-app-new")

            r0 = upserted[0][0]
            r1 = upserted[1][0]
            r2 = upserted[2][0]
            r3 = upserted[3][0]
            updated_true = await repo.update_repo(r0.id, portal_enabled=True)
            assert updated_true.portal_enabled is True
            cleared_null = await repo.update_repo(r0.id, clear_portal_enabled=True)
            assert cleared_null.portal_enabled is None
            reloaded_r0 = await repo.get_repo(r0.id)
            assert reloaded_r0 is not None and reloaded_r0.portal_enabled is None

            assert r0.tracked_branches == ("main", "release/*")
            assert r1.tracked_branches == ("main",)

            # Omitting tracked_branches on bulk_upsert preserves custom patterns AND auto-syncs single-default repos!
            updated_batch = await repo.bulk_upsert_repos(
                [
                    RepoUpsertInput(forge="github", slug=r0.slug, default_branch="main"),
                    RepoUpsertInput(forge="github", slug=r1.slug, default_branch="trunk"),
                ]
            )
            assert updated_batch[0][0].tracked_branches == ("main", "release/*")
            assert updated_batch[1][0].tracked_branches == ("trunk",)
            # Restore r1 default_branch back to 'main' for downstream snapshot checks.
            await repo.update_repo(r1.id, default_branch="main")

            # Explicit tracked_branches in update_repo and bulk_upsert overwrites as expected
            patched_r0 = await repo.update_repo(r0.id, tracked_branches=["main", "release/*", "hotfix/*"])
            assert patched_r0.tracked_branches == ("main", "release/*", "hotfix/*")

            # bulk_upsert_repos with update_auth=False preserves existing auth columns
            preserved_auth = await repo.bulk_upsert_repos(
                [
                    RepoUpsertInput(
                        forge="github",
                        slug="api-live/gh-app-file",
                        default_branch="develop",
                        update_auth=False,
                    )
                ]
            )
            assert preserved_auth[0][0].default_branch == "develop"
            assert preserved_auth[0][0].github_app_id == 303
            assert preserved_auth[0][0].github_app_private_key_env == "GH_APP_KEY_2"

            # update_forge_credential merges onto locked row and validates merged state atomically
            pg_cred = await repo.create_forge_credential(
                name="pg-merge-test",
                forge="github",
                auth_kind="github_app",
                github_app_id=101,
                github_app_installation_id=202,
                github_app_private_key_env="GH_APP_KEY",
            )
            renamed_pg_cred = await repo.update_forge_credential(pg_cred.id, name="pg-merge-renamed")
            assert renamed_pg_cred.github_app_id == 101
            assert renamed_pg_cred.github_app_private_key_env == "GH_APP_KEY"
            with pytest.raises(ValueError):
                await repo.update_forge_credential(pg_cred.id, token_env="GITHUB_TOKEN")
            assert await repo.delete_forge_credential(pg_cred.id) is True

            # Verify worker-table read paths (portal metadata, branch snapshots, pinned-SHA tie-break, batched active_jobs) if migrated
            async with engine.begin() as conn:
                has_snapshots = (await conn.execute(text("SELECT to_regclass('public.snapshots')"))).scalar()
                has_jobs = (await conn.execute(text("SELECT to_regclass('public.index_jobs')"))).scalar()
                if has_snapshots and has_jobs:
                    await conn.execute(text("TRUNCATE TABLE index_jobs, snapshots RESTART IDENTITY CASCADE"))
                    portal_built_ts = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
                    shared_sha = "c" * 40
                    portal_prefix = f"portals/repo-{r0.id}/{shared_sha}/"
                    # Insert main built EARLIER (with portal metadata) and release/2.x built LATER on the SAME commit SHA!
                    await conn.execute(
                        text(
                            "INSERT INTO snapshots "
                            "(repo_id, commit_sha, branch, schema_version, embedding_schema_version, "
                            " uncompressed_sha256, uncompressed_bytes, zstd_object_key, zstd_sha256, zstd_bytes, "
                            " gzip_object_key, gzip_sha256, gzip_bytes, has_embeddings, "
                            " portal_prefix, portal_built_at, portal_warning, is_latest, built_at, build_duration_ms) "
                            "VALUES "
                            "(:rid, :sha, 'main', '4', '', :h, 10, 'k/shared.zst', :h, 5, 'k/shared.gz', :h, 6, FALSE, "
                            " :portal_prefix, :portal_built_at, :portal_warning, TRUE, NOW() - INTERVAL '10 minutes', 10), "
                            "(:rid, :sha, 'release/2.x', '4', '', :h, 10, 'k/shared.zst', :h, 5, 'k/shared.gz', :h, 6, FALSE, "
                            " NULL, NULL, NULL, TRUE, NOW(), 10)"
                        ),
                        {
                            "rid": r0.id,
                            "sha": shared_sha,
                            "h": "1" * 64,
                            "portal_prefix": portal_prefix,
                            "portal_built_at": portal_built_ts,
                            "portal_warning": "non-fatal live warning",
                        },
                    )

            if has_snapshots and has_jobs:
                latest_snap = await repo.get_latest_snapshot(r0.id)
                assert latest_snap is not None
                assert latest_snap.portal_prefix == f"portals/repo-{r0.id}/{'c' * 40}/"
                assert latest_snap.portal_built_at == datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
                assert latest_snap.portal_warning == "non-fatal live warning"
                branch_snaps = await repo.get_branch_latest_snapshots_for_repos([r0.id])
                assert sorted(s.branch for s in branch_snaps[r0.id]) == ["main", "release/2.x"]
                assert await repo.count_indexed_repos() == 1
                # Pinned SHA with omitted branch MUST prefer repo.default_branch ('main') even though release/2.x was built later!
                tie_broken = await repo.get_snapshot_by_sha(r0.id, "c" * 40)
                assert tie_broken is not None and tie_broken.branch == "main"
                assert tie_broken.portal_prefix == latest_snap.portal_prefix
                explicit_rel = await repo.get_snapshot_by_sha(r0.id, "c" * 40, branch="release/2.x")
                assert explicit_rel is not None and explicit_rel.branch == "release/2.x"

                # Verify list_snapshots branch, has_portal (NULL/blank vs non-empty), ordering, and limit clamping on PG 18
                async with engine.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO snapshots "
                            "(repo_id, commit_sha, branch, schema_version, embedding_schema_version, "
                            " uncompressed_sha256, uncompressed_bytes, zstd_object_key, zstd_sha256, zstd_bytes, "
                            " gzip_object_key, gzip_sha256, gzip_bytes, has_embeddings, "
                            " portal_prefix, portal_built_at, portal_warning, is_latest, built_at, build_duration_ms) "
                            "VALUES "
                            "(:rid, :sha_blank, 'main', '4', '', :h, 10, 'k/blank.zst', :h, 5, 'k/blank.gz', :h, 6, FALSE, "
                            " ' \t\n\r\f\v ', NULL, 'empty portal prefix', FALSE, NOW() - INTERVAL '20 minutes', 10)"
                        ),
                        {"rid": r0.id, "sha_blank": "d" * 40, "h": "1" * 64},
                    )
                all_pg_snaps = await repo.list_snapshots(r0.id, limit=500)
                assert [s.branch for s in all_pg_snaps] == ["release/2.x", "main", "main"]
                assert len(await repo.list_snapshots(r0.id, limit=0)) == 1
                assert [s.branch for s in await repo.list_snapshots(r0.id, branch="release/2.x")] == ["release/2.x"]
                pg_with_portal = await repo.list_snapshots(r0.id, has_portal=True)
                assert len(pg_with_portal) == 1 and pg_with_portal[0].commit_sha == "c" * 40
                pg_without_portal = await repo.list_snapshots(r0.id, has_portal=False)
                assert len(pg_without_portal) == 2
                assert {s.commit_sha for s in pg_without_portal} == {"c" * 40, "d" * 40}

                j_main = await repo.enqueue_job(r0.id, branch="main", trigger_source="admin")
                j_rel = await repo.enqueue_job(r0.id, branch="release/2.x", trigger_source="admin")
                assert j_main.id != j_rel.id
                active_map = await repo.get_active_jobs_for_repos([r0.id, r1.id])
                assert sorted(j.branch for j in active_map[r0.id]) == ["main", "release/2.x"]
                assert active_map[r1.id] == []
                # Clean r0 snapshots so downstream PR #8 assertions see r0 with 0 snapshots!
                async with engine.begin() as conn:
                    await conn.execute(text("DELETE FROM index_jobs WHERE repo_id = :rid"), {"rid": r0.id})
                    await conn.execute(text("DELETE FROM snapshots WHERE repo_id = :rid"), {"rid": r0.id})

            plain, pref, thash = generate_api_token("read")
            tok = await repo.create_api_token(
                name="live-reader",
                token_prefix=pref,
                token_hash=thash,
                role="read",
                scope_mode="selected_repos",
                repo_ids=[r0.id],
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            auth = TokenAuthenticator(repo)
            p = await auth.authenticate_bearer(f"Bearer {plain}")
            assert p.token_id == tok.id and p.can_access_repo(r0.id) is True
            await repo.append_audit_event(
                actor=p.actor_label, action="live.ok", target_type="repo", target_id=str(r0.id)
            )
            assert len(await repo.list_audit_events(action="live.ok")) == 1

            # Discovery sources CRUD, unique/CHECK constraints, request_sync, and ON DELETE SET NULL on repos
            ds_gh = await repo.create_discovery_source(
                forge="github",
                org_or_group="Acme-Live",
                api_base_url="https://ghe.acme.internal/api/v3",
                token_env="GITHUB_TOKEN",
                webhook_secret_env="GITHUB_WEBHOOK_SECRET",
                topic_filter=["eidos", "backend"],
                include_regex="^acme-live/",
                exclude_regex="-archived$",
                auto_provision_webhook=True,
                sync_interval_seconds=1800,
            )
            assert ds_gh.org_or_group == "acme-live" and ds_gh.topic_filter == ("eidos", "backend")
            ds_gl = await repo.create_discovery_source(
                forge="gitlab",
                org_or_group="acme/platform",
                sync_interval_seconds=0,
                enabled=False,
            )
            assert (await repo.get_discovery_source(ds_gh.id)) is not None
            assert len(await repo.list_discovery_sources(forge="github")) == 1
            assert len(await repo.list_discovery_sources(enabled_only=True)) == 1
            assert len(await repo.list_discovery_sources()) == 2

            # Unique constraint (forge, org_or_group)
            with pytest.raises(ValueError, match="already exists"):
                await repo.create_discovery_source(forge="github", org_or_group="acme-live")

            # DB CHECK constraints (forge, sync_interval_seconds, non-negative counts)
            async with engine.begin() as conn:
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text("INSERT INTO discovery_sources (forge, org_or_group) VALUES ('bitbucket', 'bad-org')")
                        )
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "INSERT INTO discovery_sources (forge, org_or_group, sync_interval_seconds) "
                                "VALUES ('github', 'bad-interval', 30)"
                            )
                        )
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(
                            text(
                                "INSERT INTO discovery_sources (forge, org_or_group, last_discovered_count) "
                                "VALUES ('github', 'bad-count', -1)"
                            )
                        )

            # Update & clear nullable fields + request_discovery_source_sync
            updated_ds = await repo.update_discovery_source(
                ds_gh.id,
                clear_api_base_url=True,
                clear_token_env=True,
                clear_webhook_secret_env=True,
                clear_include_regex=True,
                clear_exclude_regex=True,
                topic_filter=[],
                sync_interval_seconds=3600,
            )
            assert updated_ds.api_base_url is None and updated_ds.token_env is None
            assert updated_ds.include_regex is None and updated_ds.topic_filter == ()
            queued_ds = await repo.request_discovery_source_sync(ds_gl.id)
            assert queued_ds.sync_requested_at is not None and queued_ds.next_sync_at is not None

            # Verify ON DELETE SET NULL preserves repo while clearing repos.discovery_source_id
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE repos SET discovery_source_id = :sid WHERE id = :rid"),
                    {"sid": ds_gh.id, "rid": r0.id},
                )
            assert await repo.delete_discovery_source(ds_gh.id) is True
            assert await repo.delete_discovery_source(ds_gh.id) is False
            r0_after = await repo.get_repo(r0.id)
            assert r0_after is not None and r0_after.discovery_source_id is None

            # Seed real snapshots rows across r1, r2, r3 (leaving r0 with 0 snapshots) via raw SQL.
            base_time = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)

            async def _insert_snapshot(
                conn: Any,
                *,
                repo_id: int,
                commit_sha: str,
                schema_version: str = "4",
                embedding_schema_version: str = "",
                has_embeddings: bool = False,
                is_latest: bool = False,
                built_at: datetime,
            ) -> int:
                suffix = f"{repo_id}-{commit_sha[:8]}-{schema_version}-{embedding_schema_version or 'none'}"
                digest = (commit_sha + "0" * 24)[:64]
                sid = (
                    await conn.execute(
                        text(
                            "INSERT INTO snapshots ("
                            "repo_id, commit_sha, branch, schema_version, embedding_schema_version, "
                            "uncompressed_sha256, uncompressed_bytes, zstd_object_key, zstd_sha256, zstd_bytes, "
                            "gzip_object_key, gzip_sha256, gzip_bytes, has_embeddings, is_latest, built_at, build_duration_ms"
                            ") VALUES ("
                            ":repo_id, :commit_sha, 'main', :schema_version, :embedding_schema_version, "
                            ":digest, 100, :zkey, :digest, 50, :gkey, :digest, 60, :has_embeddings, :is_latest, :built_at, 10"
                            ") RETURNING id"
                        ),
                        {
                            "repo_id": repo_id,
                            "commit_sha": commit_sha,
                            "schema_version": schema_version,
                            "embedding_schema_version": embedding_schema_version,
                            "digest": digest,
                            "zkey": f"snapshots/{suffix}.zst",
                            "gkey": f"snapshots/{suffix}.gz",
                            "has_embeddings": has_embeddings,
                            "is_latest": is_latest,
                            "built_at": built_at,
                        },
                    )
                ).scalar_one()
                return int(sid)

            async with engine.begin() as conn:
                # r1: is_latest=True has OLDER built_at than two newer backfills.
                s_r1_latest_old = await _insert_snapshot(
                    conn,
                    repo_id=r1.id,
                    commit_sha="1" * 40,
                    is_latest=True,
                    built_at=base_time,
                )
                s_r1_bf_mid = await _insert_snapshot(
                    conn,
                    repo_id=r1.id,
                    commit_sha="2" * 40,
                    is_latest=False,
                    built_at=base_time + timedelta(minutes=10),
                )
                s_r1_bf_new = await _insert_snapshot(
                    conn,
                    repo_id=r1.id,
                    commit_sha="3" * 40,
                    is_latest=False,
                    built_at=base_time + timedelta(minutes=20),
                )

                # r2: identical built_at rows exercising id DESC tie-breaking + 4th older row dropped by limit=3.
                tie_time = base_time + timedelta(hours=1)
                s_r2_oldest = await _insert_snapshot(
                    conn,
                    repo_id=r2.id,
                    commit_sha="d" * 40,
                    is_latest=False,
                    built_at=tie_time - timedelta(minutes=5),
                )
                s_r2_tie_1 = await _insert_snapshot(
                    conn,
                    repo_id=r2.id,
                    commit_sha="a" * 40,
                    is_latest=False,
                    built_at=tie_time,
                )
                s_r2_tie_2 = await _insert_snapshot(
                    conn,
                    repo_id=r2.id,
                    commit_sha="b" * 40,
                    is_latest=False,
                    built_at=tie_time,
                )
                s_r2_tie_3 = await _insert_snapshot(
                    conn,
                    repo_id=r2.id,
                    commit_sha="c" * 40,
                    is_latest=False,
                    built_at=tie_time,
                )

                # r3: multi-schema rows for the SAME commit_sha + older v4 row.
                multi_sha = "e" * 40
                s_r3_v4_old_emb = await _insert_snapshot(
                    conn,
                    repo_id=r3.id,
                    commit_sha=multi_sha,
                    schema_version="4",
                    embedding_schema_version="",
                    has_embeddings=False,
                    is_latest=False,
                    built_at=base_time,
                )
                s_r3_v4_new_emb = await _insert_snapshot(
                    conn,
                    repo_id=r3.id,
                    commit_sha=multi_sha,
                    schema_version="4",
                    embedding_schema_version="harrier-v1",
                    has_embeddings=True,
                    is_latest=False,
                    built_at=base_time + timedelta(minutes=5),
                )
                s_r3_v5_latest = await _insert_snapshot(
                    conn,
                    repo_id=r3.id,
                    commit_sha=multi_sha,
                    schema_version="5",
                    embedding_schema_version="harrier-v1",
                    has_embeddings=True,
                    is_latest=True,
                    built_at=base_time + timedelta(minutes=10),
                )
                s_r3_older_v4 = await _insert_snapshot(
                    conn,
                    repo_id=r3.id,
                    commit_sha="f" * 40,
                    schema_version="4",
                    embedding_schema_version="harrier-v1",
                    has_embeddings=True,
                    is_latest=False,
                    built_at=base_time - timedelta(minutes=5),
                )

            # Single batched query exercising heterogeneous CASE limits across 0-snapshot, backfill, tie-break, multi-schema repos.
            batched = await repo.list_snapshots_for_repos(
                [r0.id, r1.id, r2.id, r3.id],
                max_per_repo={r1.id: 2, r2.id: 3},
                default_limit=5,
            )
            assert batched[r0.id] == []
            assert [s.id for s in batched[r1.id]] == [s_r1_bf_new, s_r1_latest_old]
            assert [s.id for s in batched[r2.id]] == [s_r2_tie_3, s_r2_tie_2, s_r2_tie_1]
            assert s_r2_oldest not in {s.id for s in batched[r2.id]}
            assert [s.id for s in batched[r3.id]] == [
                s_r3_v5_latest,
                s_r3_v4_new_emb,
                s_r3_v4_old_emb,
                s_r3_older_v4,
            ]

            # exclude_snapshot_ids runs BEFORE ROW_NUMBER(), promoting fallback rows into the retained window.
            excl_r1 = await repo.list_snapshots_for_repos(
                [r1.id],
                max_per_repo={r1.id: 1},
                default_limit=1,
                exclude_snapshot_ids=(s_r1_latest_old,),
            )
            assert [s.id for s in excl_r1[r1.id]] == [s_r1_bf_new]

            excl_both = await repo.list_snapshots_for_repos(
                [r1.id, r2.id],
                max_per_repo={r1.id: 2, r2.id: 3},
                default_limit=5,
                exclude_snapshot_ids=(s_r1_bf_new, s_r2_tie_3),
            )
            assert [s.id for s in excl_both[r1.id]] == [s_r1_bf_mid, s_r1_latest_old]
            assert [s.id for s in excl_both[r2.id]] == [s_r2_tie_2, s_r2_tie_1, s_r2_oldest]

            # Multi-schema get_snapshot_by_sha and get_latest_snapshot queries.
            by_sha_default = await repo.get_snapshot_by_sha(r3.id, multi_sha)
            assert by_sha_default is not None and by_sha_default.id == s_r3_v5_latest
            by_sha_v4 = await repo.get_snapshot_by_sha(r3.id, multi_sha, schema_version="4")
            assert by_sha_v4 is not None and by_sha_v4.id == s_r3_v4_new_emb
            by_sha_v5 = await repo.get_snapshot_by_sha(r3.id, multi_sha, schema_version="5")
            assert by_sha_v5 is not None and by_sha_v5.id == s_r3_v5_latest
            assert await repo.get_snapshot_by_sha(r3.id, multi_sha, schema_version="99") is None

            assert await repo.get_latest_snapshot(r0.id) is None
            latest_default = await repo.get_latest_snapshot(r3.id)
            assert latest_default is not None and latest_default.id == s_r3_v5_latest
            latest_v5 = await repo.get_latest_snapshot(r3.id, schema_version="5")
            assert latest_v5 is not None and latest_v5.id == s_r3_v5_latest
            latest_v4 = await repo.get_latest_snapshot(r3.id, schema_version="4")
            assert latest_v4 is not None and latest_v4.id == s_r3_v4_new_emb
            assert await repo.get_latest_snapshot(r3.id, schema_version="99") is None
        finally:
            await engine.dispose()

    asyncio.run(_exercise())
