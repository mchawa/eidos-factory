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
from api_index.db.models import ApiToken, AuditEvent, DiscoverySource, Repo, ServerSettings
from api_index.db.seed import seed_server_defaults, seed_server_defaults_in_session
from api_index.repositories import PostgresApiIndexRepository
from api_index.repositories.postgres import _is_undefined_table_error
from api_index.services.auth import TokenAuthenticator, generate_api_token
from factory_core.db.engine import create_async_db_engine
from factory_core.db.types import JobStateConflictError, RepoUpsertInput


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
            self.compiled_sql.append(str(stmt.compile(dialect=postgresql.dialect())))
        else:
            self.compiled_sql.append(str(stmt))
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
        # 1. check_health (session_factory path + error path)
        repo_ok, _ = _make_repo([_FakeResult(scalar=1)])
        assert await repo_ok.check_health() is True
        repo_err, _ = _make_repo([OperationalError("SELECT 1", {}, Exception("down"))])
        assert await repo_err.check_health() is False

        # 2. ServerSettings get, atomic ON CONFLICT DO UPDATE, and seed_server_defaults
        s_model = ServerSettings(id=1, updated_at=now)
        repo_s, sess_s = _make_repo([_FakeResult(scalar=s_model), _FakeResult(scalar=s_model)])
        got_s = await repo_s.get_server_settings()
        assert got_s is not None and got_s.id == 1
        upd_s = await repo_s.update_server_settings(
            enable_embeddings=False,
            default_history_depth=600,
            default_max_snapshots=8,
            default_poll_interval_seconds=120,
            public_api_url="https://api.example.com",
            default_rate_limit_rpm=200,
            presigned_redirect_enabled=True,
            presigned_ttl_seconds=600,
        )
        assert upd_s.id == 1
        assert any("ON CONFLICT (id) DO UPDATE" in sql for sql in sess_s.compiled_sql)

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
        r_model = Repo(id=10, forge="github", slug="acme/api", default_branch="main", created_at=now, updated_at=now)
        repo_c, _ = _make_repo([])
        created = await repo_c.create_repo(forge="github", slug="Acme/Api")
        assert created.slug == "acme/api"

        repo_dup, _ = _make_repo([])
        orig_flush = _RecordingSession.flush

        async def _dup_flush(self: _RecordingSession) -> None:
            raise IntegrityError("INSERT", {}, Exception("duplicate"))

        _RecordingSession.flush = _dup_flush  # type: ignore[method-assign]
        try:
            with pytest.raises(ValueError, match="already exists"):
                await repo_dup.create_repo(forge="github", slug="acme/api")
        finally:
            _RecordingSession.flush = orig_flush  # type: ignore[method-assign]

        repo_bulk, sess_bulk = _make_repo([_FakeResult(one=(r_model, True))])
        assert await repo_bulk.bulk_upsert_repos([]) == []
        upserted_item, was_created = await repo_bulk.upsert_repo(RepoUpsertInput(forge="github", slug="acme/api"))
        assert was_created is True and upserted_item.id == 10
        assert any("ON CONFLICT ON CONSTRAINT repos_forge_slug_key DO UPDATE" in sql for sql in sess_bulk.compiled_sql)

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
                _FakeResult(scalar=r_model),  # update_repo
                _FakeResult(scalar=r_model),  # update_repo clear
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

        upd_r = await repo_rd.update_repo(
            10,
            default_branch="dev",
            clone_url="https://github.com/acme/api.git",
            token_env="GITHUB_TOKEN",
            webhook_secret_env="GITHUB_WEBHOOK_SECRET",
            enabled=False,
            index_enabled=False,
            history_depth=100,
            max_snapshots=3,
            poll_interval_seconds=60,
        )
        assert upd_r.default_branch == "dev"
        clr_r = await repo_rd.update_repo(
            10,
            clear_clone_url=True,
            clear_token_env=True,
            clear_webhook_secret_env=True,
            clear_history_depth=True,
            clear_max_snapshots=True,
            clear_poll_interval_seconds=True,
        )
        assert clr_r.clone_url is None and clr_r.history_depth is None
        with pytest.raises(KeyError):
            await repo_rd.update_repo(999, enabled=True)
        assert await repo_rd.delete_repo(999) is False
        delete_sql_start = len(sess_rd.compiled_sql)
        assert await repo_rd.delete_repo(10) is True
        delete_sql = sess_rd.compiled_sql[delete_sql_start:]
        assert delete_sql[0].startswith("SELECT pg_advisory_xact_lock(")
        assert "DELETE FROM repos" in delete_sql[1]
        assert sess_rd.rollbacks == 3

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

        # 4. Snapshots read + batch helpers (Core mappings rows)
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
            "is_latest": True,
            "built_at": now,
            "build_duration_ms": 10,
        }
        repo_sn, _ = _make_repo(
            [
                _FakeResult(mappings_rows=[snap_row]),
                _FakeResult(mappings_rows=[snap_row]),
                _FakeResult(mappings_rows=[snap_row]),
                _FakeResult(mappings_rows=[snap_row]),
                _FakeResult(scalar=1),
                _FakeResult(mappings_rows=[snap_row]),
                _FakeResult(rows=[(10, 2)]),
            ]
        )
        assert (await repo_sn.get_snapshot(5)) is not None
        assert (await repo_sn.get_latest_snapshot(10)) is not None
        assert (
            await repo_sn.get_snapshot_by_sha(10, "a" * 40, schema_version="4", embedding_schema_version="harrier-v1")
        ) is not None
        assert len(await repo_sn.list_snapshots(10)) == 1
        assert await repo_sn.count_indexed_repos() == 1
        assert await repo_sn.get_latest_snapshots_for_repos([]) == {}
        assert (await repo_sn.get_latest_snapshots_for_repos([10]))[10].id == 5
        assert await repo_sn.count_snapshots_for_repos([]) == {}
        assert await repo_sn.count_snapshots_for_repos([10, 11]) == {10: 2, 11: 0}

        # 5. Jobs: enqueue (pure-SQL enqueue_index_job_in_session), get, list, retry, cancel, get_queue_stats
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
        j_failed_row = {**j_queued_row, "id": 22, "status": "failed", "attempts": 3}
        j_cancelled_row = {**j_queued_row, "status": "cancelled", "error_message": "stop", "finished_at": now}
        repo_jb, sess_jb = _make_repo(
            [
                _FakeResult(),  # advisory lock
                _FakeResult(scalar="main"),  # repo default_branch lookup
                _FakeResult(mappings_rows=[j_queued_row]),  # ON CONFLICT RETURNING
                _FakeResult(mappings_rows=[j_queued_row]),  # get_job
                _FakeResult(mappings_rows=[j_queued_row]),  # list_jobs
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
        assert any("ON CONFLICT (repo_id)" in sql for sql in sess_jb.compiled_sql)
        assert (await repo_jb.get_job(21)) is not None
        assert len(await repo_jb.list_jobs(repo_id=10, status="queued")) == 1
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

    asyncio.run(_run())


_TEST_DB_URL = os.environ.get("EIDOS_FACTORY_TEST_DATABASE_URL", "").strip()


@pytest.mark.postgres
@pytest.mark.skipif(
    not _TEST_DB_URL,
    reason="Set EIDOS_FACTORY_TEST_DATABASE_URL to run live PostgreSQL 18 integration tests.",
)
def test_live_postgres_api_index_repository_roundtrip() -> None:
    """Exercise PostgresApiIndexRepository end-to-end against live PostgreSQL 18."""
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
                        "TRUNCATE TABLE audit_events, api_token_repos, api_tokens, repos, discovery_sources "
                        "RESTART IDENTITY CASCADE"
                    )
                )
            repo = PostgresApiIndexRepository(engine)
            assert await repo.check_health() is True
            settings = await repo.update_server_settings(default_history_depth=600)
            assert settings.default_history_depth == 600

            items = [RepoUpsertInput(forge="github", slug=f"api-live/r-{i:03d}") for i in range(10)]
            upserted = await repo.bulk_upsert_repos(items)
            assert len(upserted) == 10 and all(is_new for _, is_new in upserted)
            assert await repo.count_repos() == 10

            r0 = upserted[0][0]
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
        finally:
            await engine.dispose()

    asyncio.run(_exercise())
