"""Tests for FactoryStateStore implementations (in-memory and SQLModel/Psycopg v3 Postgres store)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from factory_core.db import (
    AuditEvent,
    DeltaLock,
    InMemoryFactoryStateStore,
    LockRequest,
    PostgresFactoryStateStore,
    Repo,
    TicketRecord,
)

PG_DIALECT = postgresql.dialect()


class _FakeMappingResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _FakeScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return self._items

    def first(self) -> Any:
        return self._items[0] if self._items else None


class _FakeExecuteResult:
    def __init__(
        self,
        *,
        rows: list[dict[str, Any]] | None = None,
        scalars: list[Any] | None = None,
        tuple_rows: list[tuple[Any, ...]] | None = None,
        scalar_one: Any = None,
        rowcount: int = 2,
    ) -> None:
        self._rows = rows or []
        self._scalars = scalars or []
        self._tuple_rows = tuple_rows or []
        self._scalar_one = scalar_one
        self.rowcount = rowcount

    def mappings(self) -> _FakeMappingResult:
        return _FakeMappingResult(self._rows)

    def scalars(self) -> _FakeScalarResult:
        return _FakeScalarResult(self._scalars)

    def scalar_one(self) -> Any:
        return self._scalar_one

    def all(self) -> list[tuple[Any, ...]]:
        return self._tuple_rows


class _FakeSession:
    def __init__(self) -> None:
        self.statements: list[tuple[str, dict[str, Any]]] = []
        self.added: list[Any] = []
        self.rows: list[dict[str, Any]] = []
        self.scalars: list[Any] = []
        self.tuple_rows: list[tuple[Any, ...]] = []
        self.scalar_one: Any = 7
        self.rowcount: int = 2
        self.tx_events: list[str] = []
        self.queue: list[_FakeExecuteResult | Exception] = []

    @asynccontextmanager
    async def begin(self) -> AsyncGenerator[None]:
        self.tx_events.append("BEGIN")
        yield
        self.tx_events.append("COMMIT")

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeExecuteResult:
        compiled = stmt.compile(dialect=PG_DIALECT)
        bound = dict(compiled.params or {})
        if params:
            bound.update(params)
        self.statements.append((str(compiled), bound))
        if self.queue:
            nxt = self.queue.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return _FakeExecuteResult(
            rows=self.rows,
            scalars=self.scalars,
            tuple_rows=self.tuple_rows,
            scalar_one=self.scalar_one,
            rowcount=self.rowcount,
        )

    def add(self, instance: Any) -> None:
        self.added.append(instance)


def _session_factory(session: _FakeSession):
    @asynccontextmanager
    async def _open() -> AsyncGenerator[_FakeSession]:
        yield session

    return _open


def test_in_memory_store_lifecycle_and_audit() -> None:
    """Verify ticket approval, state transitions, lock dedup/retention, release, and audit logging."""

    async def _run() -> None:
        store = InMemoryFactoryStateStore()
        store.seed_ticket(TicketRecord(id=1, repo_id=1, title="Demo", body="Body", mode="planned", state="planning"))
        await store.update_ticket_state(1, "awaiting_spec_approval")
        await store.record_ticket_approval(1, approved_contract_hash="AB" * 32, approved_by="alice")
        await store.append_audit_event(ticket_id=1, actor="alice", event_type="spec_approved", payload={"pr": 42})

        ticket = store.get_ticket(1)
        assert ticket is not None
        assert ticket.state == "awaiting_spec_approval"
        assert ticket.approved_contract_hash == "ab" * 32
        assert ticket.approved_by == "alice"
        assert len(store.audit_events) == 1
        assert store.audit_events[0].payload == {"pr": 42}

        # Duplicate entry with read_guard after modify must NOT downgrade write lock
        res = await store.try_acquire_locks(
            1,
            1,
            [
                LockRequest("entity_direct", "CMP-A", "modify"),
                LockRequest("entity_direct", "CMP-A", "read_guard"),
            ],
        )
        assert res.acquired is True
        active = await store.list_active_locks(1)
        assert len(active) == 1 and active[0].operation == "modify"

        # Same-ticket write lock must NOT downgrade to read_guard
        res_same = await store.try_acquire_locks(
            1,
            1,
            [LockRequest("entity_direct", "CMP-A", "read_guard")],
        )
        assert res_same.acquired is True
        active_after = await store.list_active_locks(1)
        assert len(active_after) == 1 and active_after[0].operation == "modify"

        # Another ticket holding CMP-B blocks ticket 1 from expanding without clobbering CMP-A 'held'
        await store.try_acquire_locks(1, 2, [LockRequest("entity_direct", "CMP-B", "modify")])
        res_conflict = await store.try_acquire_locks(
            1,
            1,
            [LockRequest("entity_direct", "CMP-A", "modify"), LockRequest("entity_direct", "CMP-B", "modify")],
        )
        assert res_conflict.acquired is False
        t1_locks = {r.scope_key: r.lock_state for r in await store.list_active_locks(1) if r.ticket_id == 1}
        assert t1_locks == {"CMP-A": "held", "CMP-B": "declared"}

        assert await store.release_locks(1, 1) == 2
        assert await store.release_locks(1, 2) == 1
        assert await store.list_active_locks(1) == []

        # Full repo/ticket/draft-PR/PR-closed/worker-run/wave-batch/staged-artifact lifecycle
        repo1 = await store.register_repo("mchawa/Demo", "github", default_branch="main")
        repo1_again = await store.register_repo("mchawa/demo", "github", default_branch="main")
        assert repo1.id == repo1_again.id
        found_repo = await store.get_repo_by_forge_slug("github", "MCHAWA/DEMO")
        assert found_repo is not None and found_repo.id == repo1.id

        t_rec = await store.upsert_ticket(
            77, repo_id=repo1.id, title="T77", body="B77", mode="planned", state="queued", priority=5
        )
        assert t_rec.id == 77 and t_rec.state == "queued"
        # Idempotent upsert preserves existing row
        t_rec2 = await store.upsert_ticket(77, repo_id=repo1.id, title="Overwrite", body="", mode="direct")
        assert t_rec2.title == "T77"

        await store.record_draft_pr(
            77,
            pr_number=88,
            branch_name="factory/ticket-77",
            draft_head_sha="sha77",
            dlt_id="DLT-2026-077",
            approved_contract_hash="99" * 32,
        )
        assert await store.find_waiting_ticket_by_pr(repo1.id, 88, head_sha="SHA77") == (77, "99" * 32)
        assert await store.find_waiting_ticket_by_pr(repo1.id, 88, head_sha="wrong") is None

        await store.try_acquire_locks(repo1.id, 77, [LockRequest("entity_direct", "CMP-Z", "modify")])
        closed_ids = await store.record_ticket_pr_closed(repo1.id, 88, merged=True)
        assert closed_ids == [77]
        closed_t = store.get_ticket(77)
        assert closed_t is not None and closed_t.state == "merged" and closed_t.merged_at is not None
        assert await store.list_active_locks(repo1.id) == []

        run_id = await store.record_worker_run(
            ticket_id=77, stage="build", provider="anthropic", model="claude", harness="goose", exit_code=0
        )
        assert run_id >= 1 and len(store.worker_runs) == 1
        wave_id = await store.record_wave_batch(repo_id=repo1.id, wave_branch="wave/1", state="merged", ticket_ids=[77])
        assert wave_id >= 1 and len(store.wave_batches) == 1

        digest = "ab" * 32
        await store.save_staged_artifact_row(
            digest,
            repo_id=repo1.id,
            ticket_id=77,
            pr_number=88,
            branch="factory/ticket-77",
            base_head_sha="sha77",
            spec_id="DLT-2026-077",
            delta_path="eidos/deltas/dlt-2026-077.md",
            spec_verified=True,
            payload={"patch_sha256": digest},
        )
        assert await store.load_staged_artifact_row(digest) == {"patch_sha256": digest}
        assert (
            await store.load_staged_review_row(
                digest, repo_id=repo1.id, ticket_id=77, spec_id="DLT-2026-077", pr_number=88
            )
            is False
        )
        await store.save_staged_review_row(
            digest,
            repo_id=repo1.id,
            ticket_id=77,
            spec_id="DLT-2026-077",
            pr_number=88,
            approved=True,
            reason="clean",
        )
        assert (
            await store.load_staged_review_row(
                digest, repo_id=repo1.id, ticket_id=77, spec_id="DLT-2026-077", pr_number=88
            )
            is True
        )

        # find_waiting_ticket_by_pr matches only awaiting_spec_approval rows with a stored contract hash
        assert await store.find_waiting_ticket_by_pr(1, 42) is None
        store.seed_ticket(
            TicketRecord(
                id=2,
                repo_id=1,
                title="Waiting",
                body="Body",
                mode="planned",
                state="awaiting_spec_approval",
                pr_number=42,
                approved_contract_hash="cd" * 32,
            )
        )
        store.seed_ticket(
            TicketRecord(
                id=3,
                repo_id=1,
                title="WrongState",
                body="Body",
                mode="planned",
                state="building",
                pr_number=43,
                approved_contract_hash="ef" * 32,
            )
        )
        store.seed_ticket(
            TicketRecord(
                id=4,
                repo_id=1,
                title="MissingHash",
                body="Body",
                mode="planned",
                state="awaiting_spec_approval",
                pr_number=44,
                approved_contract_hash=None,
            )
        )
        assert await store.find_waiting_ticket_by_pr(1, 42) == (2, "cd" * 32)
        assert await store.find_waiting_ticket_by_pr(2, 42) is None
        assert await store.find_waiting_ticket_by_pr(1, 43) is None
        assert await store.find_waiting_ticket_by_pr(1, 44) is None

        # Deterministic tie-break by (updated_at, id) descending and head_sha check
        same_ts = datetime.now(UTC)
        store.seed_ticket(
            TicketRecord(
                id=5,
                repo_id=1,
                title="TieOld",
                body="Body",
                mode="planned",
                state="awaiting_spec_approval",
                pr_number=50,
                base_commit_sha="aaa111",
                approved_contract_hash="11" * 32,
                updated_at=same_ts,
            )
        )
        store.seed_ticket(
            TicketRecord(
                id=6,
                repo_id=1,
                title="TieNew",
                body="Body",
                mode="planned",
                state="awaiting_spec_approval",
                pr_number=50,
                base_commit_sha="bbb222",
                approved_contract_hash="22" * 32,
                updated_at=same_ts,
            )
        )
        assert await store.find_waiting_ticket_by_pr(1, 50) == (6, "22" * 32)
        assert await store.find_waiting_ticket_by_pr(1, 50, head_sha="BBB222") == (6, "22" * 32)
        assert await store.find_waiting_ticket_by_pr(1, 50, head_sha="aaa111") is None

        with pytest.raises(KeyError):
            await store.update_ticket_state(999, "failed")
        with pytest.raises(KeyError):
            await store.record_ticket_approval(999, approved_contract_hash="0" * 64, approved_by="bob")

    asyncio.run(_run())


def test_postgres_store_sqlmodel_and_advisory_locking() -> None:
    """Verify PostgresFactoryStateStore compiles PostgreSQL SQLModel statements, advisory locks, and KeyError on 0 rows."""
    with pytest.raises(ValueError, match="engine or session_factory"):
        PostgresFactoryStateStore()

    async def _run() -> None:
        session = _FakeSession()
        store = PostgresFactoryStateStore(session_factory=_session_factory(session))

        seq = await store.allocate_spec_seq(1, "DLT", 2026)
        assert seq == 7
        alloc_sql, alloc_params = session.statements[-1]
        assert "INSERT INTO spec_allocations" in alloc_sql
        assert "ON CONFLICT (repo_id, prefix, year) DO UPDATE" in alloc_sql
        assert "RETURNING spec_allocations.last_seq" in alloc_sql
        assert alloc_params["prefix"] == "DLT" and alloc_params["year"] == 2026

        # Empty locks short-circuit
        assert (await store.try_acquire_locks(1, 10, [])).acquired is True

        # Overlapping write vs read_guard conflicts and uses domain advisory lock + write-lock downgrade guard + WHERE guard
        session.rows = [{"ticket_id": 2, "scope_key": "CMP-A", "operation": "read_guard"}]
        conflict = await store.try_acquire_locks(
            1,
            10,
            [LockRequest("entity_direct", "CMP-A", "modify"), LockRequest("entity_direct", "CMP-A", "read_guard")],
        )
        assert conflict.acquired is False
        assert conflict.conflicting_ticket_ids == (2,)
        assert conflict.conflicting_scope_keys == ("CMP-A",)
        assert any(
            "hashtextextended" in sql and params.get("lock_key") == "eidos-factory:delta_locks:1"
            for sql, params in session.statements
        )
        upsert_sql, upsert_params = next(s for s in session.statements if s[0].startswith("INSERT INTO delta_locks"))
        assert "ON CONFLICT (repo_id, ticket_id, scope_kind, scope_key) DO UPDATE" in upsert_sql
        assert "CASE WHEN" in upsert_sql
        assert "WHERE NOT (delta_locks.lock_state = " in upsert_sql
        assert "excluded.lock_state = " in upsert_sql
        assert upsert_params["operation_m0"] == "modify"
        assert upsert_params["lock_state_m0"] == "declared"
        assert "held" in upsert_params.values() and "declared" in upsert_params.values()
        assert session.tx_events[-2:] == ["BEGIN", "COMMIT"]

        # Disjoint read_guard acquires held
        session.rows = [{"ticket_id": 2, "scope_key": "CMP-B", "operation": "read_guard"}]
        stmts_before_disjoint = len(session.statements)
        ok = await store.try_acquire_locks(1, 11, [LockRequest("entity_blast_radius", "CMP-B", "read_guard")])
        assert ok.acquired is True
        disjoint_sql, disjoint_params = next(
            s for s in session.statements[stmts_before_disjoint:] if s[0].startswith("INSERT INTO delta_locks")
        )
        assert disjoint_sql.startswith("INSERT INTO delta_locks")
        assert disjoint_params["lock_state_m0"] == "held"
        assert any("pg_notify" in sql for sql, _ in session.statements[stmts_before_disjoint:])

        # release_locks takes per-repo pg_advisory_xact_lock before updating delta_locks
        stmts_before_release = len(session.statements)
        assert await store.release_locks(1, 11) == 2
        release_stmts = session.statements[stmts_before_release:]
        assert any(
            "hashtextextended" in sql and params.get("lock_key") == "eidos-factory:delta_locks:1"
            for sql, params in release_stmts
        )
        assert any("UPDATE delta_locks SET lock_state=" in sql for sql, _ in release_stmts)

        now = datetime.now(UTC)
        session.scalars = [
            DeltaLock(
                repo_id=1,
                ticket_id=2,
                scope_kind="entity_direct",
                scope_key="CMP-A",
                operation="modify",
                lock_state="held",
                updated_at=now,
            )
        ]
        active = await store.list_active_locks(1)
        assert len(active) == 1 and active[0].scope_key == "CMP-A"

        await store.record_ticket_approval(10, approved_contract_hash="FF" * 32, approved_by="alice", approved_at=now)
        approval_sql, approval_params = next(s for s in session.statements if "approved_contract_hash=" in s[0])
        assert "UPDATE tickets" in approval_sql
        assert approval_params["approved_contract_hash"] == "ff" * 32
        assert approval_params["approved_by"] == "alice"

        await store.update_ticket_state(10, "building")
        state_sql, state_params = next(s for s in session.statements if "SET state=" in s[0])
        assert "UPDATE tickets" in state_sql and state_params["state"] == "building"

        await store.append_audit_event(ticket_id=10, actor="alice", event_type="approved", payload={"ok": True})
        assert len(session.added) == 1
        assert isinstance(session.added[0], AuditEvent)
        assert session.added[0].payload == {"ok": True}

        # New Phase 2.1 SQLModel queries compile cleanly against PostgreSQL dialect
        from factory_core.db import Ticket

        session.scalars = [
            Repo(
                id=1,
                slug="mchawa/demo",
                forge="github",
                default_branch="main",
                internal_remote_url=None,
                created_at=now,
            )
        ]
        reg_repo = await store.register_repo("MCHAWA/Demo", "github")
        assert reg_repo.id == 1 and reg_repo.slug == "mchawa/demo"
        reg_sql, reg_params = next(s for s in reversed(session.statements) if "INSERT INTO repos" in s[0])
        assert "INSERT INTO repos" in reg_sql and "ON CONFLICT (slug) DO UPDATE" in reg_sql
        assert reg_params["slug"] == "mchawa/demo"

        session.scalars = [
            Repo(
                id=1,
                slug="mchawa/demo",
                forge="github",
                default_branch="main",
                internal_remote_url=None,
                created_at=now,
            )
        ]
        got_repo = await store.get_repo_by_forge_slug("github", "MCHAWA/DEMO")
        assert got_repo is not None and got_repo.id == 1
        assert "ORDER BY repos.id ASC" in session.statements[-1][0]

        # On ON CONFLICT (id) DO NOTHING, upsert_ticket must return the persisted row (repo_id=1), not caller args (repo_id=2)
        session.scalars = [
            Ticket(
                id=10,
                repo_id=1,
                title="Original",
                body="Original Body",
                mode="planned",
                state="queued",
                priority=100,
                created_at=now,
                updated_at=now,
            )
        ]
        up_ticket = await store.upsert_ticket(10, repo_id=2, title="Collision", body="Other", mode="direct")
        assert up_ticket.id == 10 and up_ticket.repo_id == 1 and up_ticket.title == "Original"
        assert any(
            "INSERT INTO tickets" in sql and "ON CONFLICT (id) DO NOTHING" in sql for sql, _ in session.statements
        )
        assert "SELECT tickets.id" in session.statements[-1][0]

        await store.record_draft_pr(
            10,
            pr_number=42,
            branch_name="factory/t10",
            draft_head_sha="deadbeef",
            dlt_id="DLT-2026-010",
            approved_contract_hash="ab" * 32,
        )
        assert any("draft_head_sha=" in sql for sql, _ in session.statements)

        session.rows = [{"id": 10}]
        session.scalars = [10]
        closed_pg = await store.record_ticket_pr_closed(1, 42, merged=True)
        assert closed_pg == [10]
        assert any("UPDATE tickets SET state=" in sql and "merged_at=" in sql for sql, _ in session.statements)

        session.scalar_one = 55
        assert (
            await store.record_worker_run(
                ticket_id=10, stage="build", provider="openai", model="gpt-5", harness="goose", exit_code=0
            )
            == 55
        )
        assert await store.record_wave_batch(repo_id=1, wave_branch="w1", state="merged", ticket_ids=[10]) == 55

        digest = "cd" * 32
        await store.save_staged_artifact_row(
            digest,
            repo_id=1,
            ticket_id=10,
            pr_number=42,
            branch="factory/t10",
            base_head_sha="deadbeef",
            spec_id="DLT-2026-010",
            delta_path="eidos/deltas/dlt-2026-010.md",
            spec_verified=True,
            payload={"patch_sha256": digest},
        )
        session.rows = [{"payload": {"patch_sha256": digest}}]
        assert await store.load_staged_artifact_row(digest) == {"patch_sha256": digest}
        await store.save_staged_review_row(
            digest, repo_id=1, ticket_id=10, spec_id="DLT-2026-010", pr_number=42, approved=True, reason="ok"
        )
        session.rows = [{"review_approved": True}]
        assert (
            await store.load_staged_review_row(digest, repo_id=1, ticket_id=10, spec_id="DLT-2026-010", pr_number=42)
            is True
        )

        session.rows = [
            {"id": 10, "approved_contract_hash": "ab" * 32, "draft_head_sha": "deadbeef", "base_commit_sha": None}
        ]
        assert await store.find_waiting_ticket_by_pr(1, 42, head_sha="DEADBEEF") == (10, "ab" * 32)
        assert await store.find_waiting_ticket_by_pr(1, 42, head_sha="cafebabe") is None
        lookup_sql, lookup_params = next(s for s in session.statements if "ORDER BY tickets.updated_at DESC" in s[0])
        assert "tickets.id DESC" in lookup_sql
        assert lookup_params["repo_id_1"] == 1
        assert lookup_params["pr_number_1"] == 42
        assert lookup_params["state_1"] == "awaiting_spec_approval"

        session.rows = []
        assert await store.find_waiting_ticket_by_pr(1, 999) is None

        session.scalar_one = 77
        assert await store.advance_spec_seq(1, "DLT", 2026, 77) == 77
        adv_sql, adv_params = session.statements[-1]
        assert "INSERT INTO spec_allocations" in adv_sql
        assert "ON CONFLICT (repo_id, prefix, year) DO UPDATE" in adv_sql
        assert "greatest(spec_allocations.last_seq, excluded.last_seq)" in adv_sql
        assert "RETURNING spec_allocations.last_seq" in adv_sql
        assert adv_params["last_seq"] == 77

        for bad_min_seq in (0, -5, True, 2_147_483_647):
            with pytest.raises(ValueError, match="min_seq"):
                await store.advance_spec_seq(1, "DLT", 2026, bad_min_seq)
        bad_prefix: Any = "BAD"
        with pytest.raises(ValueError, match="prefix"):
            await store.advance_spec_seq(1, bad_prefix, 2026, 1)
        with pytest.raises(ValueError, match="year"):
            await store.advance_spec_seq(1, "DLT", 1999, 1)

        session.rowcount = 0
        with pytest.raises(KeyError):
            await store.update_ticket_state(999, "failed")
        with pytest.raises(KeyError):
            await store.record_ticket_approval(999, approved_contract_hash="0" * 64, approved_by="bob")

    asyncio.run(_run())


def test_postgres_store_chunks_large_lock_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify try_acquire_locks stays under PostgreSQL's 65,535 bind parameter limit inside one transaction."""
    from factory_core.db import postgres_store as repo_mod

    assert repo_mod._LOCK_LOOKUP_CHUNK_SIZE + 3 < 65_535
    assert repo_mod._LOCK_UPSERT_CHUNK_SIZE * 6 + 2 < 65_535
    monkeypatch.setattr(repo_mod, "_LOCK_LOOKUP_CHUNK_SIZE", 2)
    monkeypatch.setattr(repo_mod, "_LOCK_UPSERT_CHUNK_SIZE", 2)

    async def _run() -> None:
        session = _FakeSession()
        session.rows = [{"ticket_id": 99, "scope_key": "CMP-4", "operation": "modify"}]
        store = PostgresFactoryStateStore(session_factory=_session_factory(session))
        reqs = [LockRequest("entity_direct", f"CMP-{i}", "read_guard") for i in range(5)]
        res = await store.try_acquire_locks(1, 20, reqs)

        assert res.acquired is False
        assert res.conflicting_ticket_ids == (99,)
        assert res.conflicting_scope_keys == ("CMP-4",)
        advisory = [s for s in session.statements if "hashtextextended" in s[0]]
        lookups = [s for s in session.statements if s[0].startswith("SELECT delta_locks.ticket_id")]
        upserts = [s for s in session.statements if s[0].startswith("INSERT INTO delta_locks")]
        assert len(advisory) == 1
        assert len(lookups) == 3
        assert len(upserts) == 3
        assert session.tx_events == ["BEGIN", "COMMIT"]
        total_rows = 0
        for _, params in upserts:
            row_states = [v for k, v in params.items() if k.startswith("lock_state_m")]
            assert row_states and all(state == "declared" for state in row_states)
            total_rows += len(row_states)
        assert total_rows == 5

    asyncio.run(_run())


def test_in_memory_and_postgres_console_queries_and_mutations() -> None:
    """Verify console read/query, ticket create/retry/flags, worker run summaries, waves, and audit listings."""
    from datetime import timedelta

    from factory_core.db import (
        Repo,
        RepoRecord,
        Ticket,
        WaveBatch,
        WaveBatchRecord,
        WorkerRun,
        WorkerRunRecord,
    )

    now = datetime.now(UTC)

    async def _run() -> None:
        # 1. InMemoryFactoryStateStore full coverage
        mem = InMemoryFactoryStateStore()
        mem.seed_repo(RepoRecord(id=1, slug="mchawa/eidos-factory", forge="github"))
        assert (await mem.get_repo(1)) is not None
        assert len(await mem.list_repos()) == 1

        t1 = await mem.create_ticket(repo_id=1, title="Plan console", body="Details", mode="planned", priority=10)
        t2 = await mem.create_ticket(
            repo_id=1, title="Child task", body="Sub", mode="direct", parent_ticket_id=t1.id, priority=20
        )
        with pytest.raises(ValueError, match="already exists"):
            await mem.create_ticket(repo_id=1, ticket_id=t1.id, title="Dup", body="", mode="direct")

        assert (await mem.fetch_ticket(t1.id)) is not None
        assert [c.id for c in await mem.list_child_tickets(t1.id)] == [t2.id]
        items, total = await mem.list_tickets(repo_id=1, mode="planned", query="console")
        assert total == 1 and items[0].id == t1.id
        counts = await mem.count_tickets_by_state(repo_id=1)
        assert counts["queued"] == 2

        with pytest.raises(ValueError, match="cannot be retried"):
            await mem.retry_ticket(t1.id)
        await mem.update_ticket_state(t1.id, "failed")
        retried = await mem.retry_ticket(t1.id)
        assert retried.state == "queued" and retried.attempts == 1
        with pytest.raises(KeyError):
            await mem.retry_ticket(9999)

        with pytest.raises(ValueError, match="merged"):
            await mem.update_ticket_flags(t1.id, reverted=True)
        await mem.update_ticket_state(t1.id, "merged")
        flagged = await mem.update_ticket_flags(t1.id, missed_conflict=True, reverted=True)
        assert flagged.missed_conflict is True and flagged.reverted is True
        with pytest.raises(KeyError):
            await mem.update_ticket_flags(9999, missed_conflict=True)

        await mem.try_acquire_locks(1, t1.id, [LockRequest("entity_direct", "CMP-A", "modify")])
        assert len(await mem.list_ticket_locks(t1.id, active_only=True)) == 1
        assert len(await mem.list_all_active_locks(repo_id=1)) == 1

        mem.seed_worker_run(
            WorkerRunRecord(
                id=1,
                ticket_id=t1.id,
                stage="build",
                provider="anthropic",
                model="claude-sonnet-4-6",
                harness="goose",
                input_tokens=1000,
                output_tokens=500,
                started_at=now - timedelta(seconds=30),
                finished_at=now,
            )
        )
        assert len(await mem.list_worker_runs(ticket_id=t1.id)) == 1
        summary = await mem.summarize_worker_runs_by_ticket([t1.id])
        assert summary[t1.id][0] == 1500
        assert summary[t1.id][1] == pytest.approx(30.0, abs=0.5)

        mem.seed_wave_batch(
            WaveBatchRecord(id=1, repo_id=1, wave_branch="factory/wave-1", state="merged", ticket_ids=(t1.id,))
        )
        assert len(await mem.list_wave_batches(repo_id=1, state="merged")) == 1

        await mem.append_audit_event(ticket_id=t1.id, actor="alice", event_type="ticket_submitted", payload={"k": 1})
        evs, ev_total = await mem.list_audit_events(ticket_id=t1.id, actor="ali", event_type="submitted")
        assert ev_total == 1 and evs[0].id == 1

        # 2. PostgresFactoryStateStore compiled SQL coverage
        session = _FakeSession()
        pg = PostgresFactoryStateStore(session_factory=_session_factory(session))

        session.scalars = [
            Repo(id=1, slug="mchawa/eidos-factory", forge="github", default_branch="main", created_at=now)
        ]
        assert len(await pg.list_repos()) == 1
        assert (await pg.get_repo(1)) is not None

        sample_ticket = Ticket(
            id=7,
            repo_id=1,
            title="PG Ticket",
            body="Body",
            mode="planned",
            state="merged",
            priority=50,
            attempts=1,
            max_attempts=3,
            missed_conflict=False,
            reverted=False,
            created_at=now,
            updated_at=now,
        )
        session.scalars = [sample_ticket]
        session.scalar_one = 1
        created_pg = await pg.create_ticket(repo_id=1, title="PG Ticket", body="Body", mode="planned", ticket_id=7)
        assert created_pg.id == 7
        assert (await pg.fetch_ticket(7)) is not None
        pg_tickets, pg_total = await pg.list_tickets(repo_id=1, state="merged", mode="planned", query="7")
        assert pg_total == 1 and len(pg_tickets) == 1
        assert len(await pg.list_child_tickets(7)) == 1
        assert (await pg.retry_ticket(7)).id == 7
        assert (await pg.update_ticket_flags(7, missed_conflict=True, reverted=True)).id == 7

        session.rows = [{"state": "merged", "cnt": 3}]
        pg_counts = await pg.count_tickets_by_state(repo_id=1)
        assert pg_counts["merged"] == 3

        session.scalars = [
            DeltaLock(
                repo_id=1,
                ticket_id=7,
                scope_kind="entity_direct",
                scope_key="CMP-X",
                operation="modify",
                lock_state="held",
                updated_at=now,
            )
        ]
        assert len(await pg.list_ticket_locks(7, active_only=True)) == 1
        assert len(await pg.list_all_active_locks(repo_id=1)) == 1

        session.scalars = [
            WorkerRun(
                id=2,
                ticket_id=7,
                stage="build",
                provider="anthropic",
                model="claude-sonnet-4-6",
                harness="goose",
                input_tokens=500,
                output_tokens=200,
                started_at=now,
                finished_at=None,
            )
        ]
        assert len(await pg.list_worker_runs(ticket_id=7, active_only=True)) == 1
        session.rows = [{"ticket_id": 7, "total_tokens": 700, "compute_seconds": 12.5}]
        assert (await pg.summarize_worker_runs_by_ticket([7]))[7] == (700, 12.5)

        session.scalars = [
            WaveBatch(id=1, repo_id=1, wave_branch="factory/wave-1", state="testing", ticket_ids=[7], created_at=now)
        ]
        assert len(await pg.list_wave_batches(repo_id=1, state="testing")) == 1

        session.scalars = [AuditEvent(id=3, ticket_id=7, actor="alice", event_type="test", payload={}, created_at=now)]
        session.scalar_one = 1
        pg_evs, pg_ev_total = await pg.list_audit_events(ticket_id=7, actor="alice", event_type="test")
        assert pg_ev_total == 1 and pg_evs[0].id == 3

        # 3. Hardening regressions: fetch_tickets_by_ids, list_recent_tickets_for_metrics, claim_ticket_approval,
        # escaped ILIKE wildcards, Unicode/BIGINT search guards, and IntegrityError mapping.
        assert [t.id for t in await mem.fetch_tickets_by_ids([t1.id, 99999])] == [t1.id]
        recent_mem = await mem.list_recent_tickets_for_metrics(repo_id=1, limit=10)
        assert len(recent_mem) == 2

        await mem.update_ticket_state(t2.id, "awaiting_spec_approval")
        await mem.record_ticket_approval(t2.id, approved_contract_hash="ab" * 32, approved_by="planner")
        assert await mem.claim_ticket_approval(t2.id, expected_contract_hash="ab" * 32, approved_by="ops") is True
        assert await mem.claim_ticket_approval(t2.id, expected_contract_hash="ab" * 32, approved_by="ops") is False
        # Conditional rollback restores prior metadata when waiting_lock owned by actor
        assert (
            await mem.release_ticket_approval_claim(
                t2.id, expected_approved_by="ops", restore_approved_by="planner", restore_approved_at=None
            )
            is True
        )
        t2_restored = await mem.fetch_ticket(t2.id)
        assert t2_restored is not None and t2_restored.state == "awaiting_spec_approval"
        assert t2_restored.approved_by == "planner"
        # Re-claim and simulate concurrent cancellation: conditional rollback must NOT overwrite cancelled state
        assert await mem.claim_ticket_approval(t2.id, expected_contract_hash="ab" * 32, approved_by="ops") is True
        await mem.update_ticket_state(t2.id, "cancelled")
        assert await mem.release_ticket_approval_claim(t2.id, expected_approved_by="ops") is False
        t2_cancelled = await mem.fetch_ticket(t2.id)
        assert t2_cancelled is not None and t2_cancelled.state == "cancelled"

        # Postgres fetch_tickets_by_ids, list_recent_tickets_for_metrics, claim_ticket_approval, rollback
        session.scalars = [sample_ticket]
        assert [t.id for t in await pg.fetch_tickets_by_ids([7, (1 << 63) + 1])] == [7]
        assert await pg.fetch_tickets_by_ids([]) == []
        assert len(await pg.list_recent_tickets_for_metrics(repo_id=1, limit=50)) == 1
        session.rowcount = 1
        assert await pg.claim_ticket_approval(7, expected_contract_hash="ab" * 32, approved_by="ops") is True
        assert await pg.release_ticket_approval_claim(7, expected_approved_by="ops") is True
        session.rowcount = 0
        assert await pg.claim_ticket_approval(7, expected_contract_hash="ab" * 32, approved_by="ops") is False
        assert await pg.release_ticket_approval_claim(7, expected_approved_by="ops") is False

        # Unicode superscript "²", huge integer, and ILIKE wildcard characters compile safely
        session.scalars = [sample_ticket]
        session.scalar_one = 1
        session.statements.clear()
        await pg.list_tickets(query="²")
        await pg.list_tickets(query="99999999999999999999999999")
        await pg.list_tickets(query=r"50%_\test")
        session.scalars = [
            AuditEvent(id=4, ticket_id=7, actor="ops_100%", event_type="spec_%", payload={}, created_at=now)
        ]
        await pg.list_audit_events(actor="ops_100%", event_type="spec_%")
        ilike_sqls = [sql for sql, _ in session.statements if "ESCAPE" in sql]
        assert ilike_sqls, "Expected ESCAPE clause in ILIKE SQL queries"
        assert any(v == r"%50\%\_\\test%" for _, params in session.statements for v in params.values())

        # Atomic update_ticket_flags missing ticket vs non-merged reverted=True
        session.scalars = []
        with pytest.raises(KeyError):
            await pg.update_ticket_flags(9999, missed_conflict=True)
        with pytest.raises(KeyError):
            await pg.update_ticket_flags(9999)

        # IntegrityError mapping on create_ticket (23503 FK -> KeyError, 23505 unique -> ValueError)
        from sqlalchemy.exc import IntegrityError

        class _PgOrigError(RuntimeError):
            def __init__(self, message: str, sqlstate: str) -> None:
                super().__init__(message)
                self.sqlstate = sqlstate

        class _ErrSession(_FakeSession):
            def __init__(self, sqlstate: str) -> None:
                super().__init__()
                self._sqlstate = sqlstate

            async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeExecuteResult:
                raise IntegrityError(
                    "INSERT INTO tickets", {}, _PgOrigError(f"pg error {self._sqlstate}", self._sqlstate)
                )

        pg_fk = PostgresFactoryStateStore(session_factory=_session_factory(_ErrSession("23503")))
        with pytest.raises(KeyError):
            await pg_fk.create_ticket(repo_id=999, title="FK fail", body="", mode="direct")
        pg_dup = PostgresFactoryStateStore(session_factory=_session_factory(_ErrSession("23505")))
        with pytest.raises(ValueError, match="already exists"):
            await pg_dup.create_ticket(repo_id=1, ticket_id=7, title="Dup fail", body="", mode="direct")

    asyncio.run(_run())


def test_circuit_breaker_persistence_wave_update_and_event_encoding() -> None:
    """Verify persistent circuit breaker CRUD, update_wave_batch, and bounded pg_notify payload encoding."""
    from factory_core.db import (
        CircuitBreakerState,
        WaveBatch,
        encode_factory_event,
        validate_pg_channel,
    )

    assert validate_pg_channel("eidos_factory_events") == "eidos_factory_events"
    with pytest.raises(ValueError, match="channel"):
        validate_pg_channel("bad-channel; DROP TABLE repos;")

    small_ev = encode_factory_event("ticket_updated", {"ticket_id": 1, "state": "merged"})
    assert '"ticket_updated"' in small_ev
    huge_ev = encode_factory_event("audit", {"ticket_id": 9, "blob": "x" * 20_000})
    assert len(huge_ev.encode("utf-8")) <= 7_000 and '"truncated":true' in huge_ev

    async def _run() -> None:
        mem = InMemoryFactoryStateStore()
        received: list[dict[str, Any]] = []
        unsub = mem.add_event_listener(received.append)

        # Default closed breaker
        initial = await mem.get_circuit_breaker()
        assert initial.state == "closed" and await mem.is_dispatch_allowed() is True

        tripped = await mem.set_circuit_breaker(
            state="open",
            manual_override=True,
            failure_rate=0.5,
            reason="provider outage",
            updated_by="ops-alice",
        )
        assert tripped.state == "open" and tripped.manual_override is True
        assert await mem.is_dispatch_allowed() is False
        assert any(ev.get("event") == "circuit_breaker_changed" for ev in received)

        reset = await mem.set_circuit_breaker(
            state="closed",
            manual_override=False,
            failure_rate=0.0,
            reason="recovered",
            updated_by="ops-alice",
        )
        assert reset.state == "closed" and await mem.is_dispatch_allowed() is True

        # update_wave_batch lifecycle
        batch_id = await mem.record_wave_batch(
            repo_id=1, wave_branch="eidos/wave-1", state="assembling", ticket_ids=[1, 2]
        )
        updated = await mem.update_wave_batch(batch_id, state="merged", ticket_ids=[1], merged=True)
        assert updated.state == "merged" and updated.ticket_ids == (1,) and updated.merged_at is not None
        with pytest.raises(KeyError):
            await mem.update_wave_batch(9999, state="aborted")
        unsub()

        # Postgres SQL compilation for circuit breaker & update_wave_batch
        now = datetime.now(UTC)
        session = _FakeSession()
        pg = PostgresFactoryStateStore(session_factory=_session_factory(session))
        session.scalars = []
        default_pg = await pg.get_circuit_breaker()
        assert default_pg.state == "closed" and await pg.is_dispatch_allowed() is True

        session.scalars = [
            CircuitBreakerState(
                breaker_key="global",
                state="open",
                manual_override=True,
                failure_rate=0.6,
                reason="storm",
                updated_by="ops",
                updated_at=now,
            )
        ]
        saved_pg = await pg.set_circuit_breaker(
            state="open",
            manual_override=True,
            failure_rate=0.6,
            reason="storm",
            updated_by="ops",
        )
        assert saved_pg.state == "open" and saved_pg.manual_override is True
        assert any("INSERT INTO circuit_breaker_state" in sql for sql, _ in session.statements)
        assert any("pg_notify" in sql for sql, _ in session.statements)
        assert await pg.is_dispatch_allowed() is False

        session.scalars = [
            WaveBatch(
                id=3,
                repo_id=1,
                wave_branch="eidos/wave-3",
                state="merged",
                ticket_ids=[10, 11],
                created_at=now,
                merged_at=now,
            )
        ]
        wb_pg = await pg.update_wave_batch(3, state="merged", ticket_ids=[10, 11], merged=True)
        assert wb_pg.id == 3 and wb_pg.state == "merged"
        assert any("UPDATE wave_batches" in sql for sql, _ in session.statements)

        session.scalars = []
        with pytest.raises(KeyError):
            await pg.update_wave_batch(404, state="aborted")

        with pytest.raises(ValueError, match="failure_rate"):
            await mem.set_circuit_breaker(state="open", manual_override=True, failure_rate=1.5)

    asyncio.run(_run())


def test_postgres_store_db_config_agents_mcps_allocations_and_leases() -> None:
    """Verify PostgreSQL SQL compilation and edge/error paths for DB config, MCPs, agents, allocations, and runtime leases."""
    from sqlalchemy.exc import IntegrityError

    from factory_core.db.models import (
        AgentProfile,
        AgentProfileMcp,
        AgentProfileRevision,
        AllocationRule,
        FactorySettings,
        HarnessConfigRow,
        McpServer,
        ProviderConfigRow,
        RuntimeLease,
    )
    from factory_core.db.types import AgentMcpBinding

    now = datetime.now(UTC)

    def _integrity_error(msg: str) -> IntegrityError:
        return IntegrityError("SQL", {}, RuntimeError(msg))

    settings_row = FactorySettings(
        id=1,
        factory_name="eidos-factory",
        setup_completed=True,
        base_ref="origin/main",
        strict_drift=True,
        fail_on_warnings=True,
        spec_approval={"label": "spec:approved"},
        protected_paths=["eidos/policies/**"],
        merge_policy={"mode": "human"},
        temporal_address="temporal:7233",
        temporal_namespace="default",
        temporal_task_queue="eidos-factory",
        holdout=None,
        allowed_egress_hosts=["api.openai.com"],
        updated_by="ops",
        updated_at=now,
    )
    repo_row = Repo(
        id=1,
        slug="acme/app",
        forge="github",
        default_branch="main",
        clone_url="https://github.com/acme/app.git",
        token_env="GITHUB_TOKEN",
        webhook_secret_env="GITHUB_WEBHOOK_SECRET",
        api_base_url=None,
        enabled=True,
        created_at=now,
    )
    prov_row = ProviderConfigRow(
        name="openai",
        api_key_env="OPENAI_API_KEY",
        max_concurrent_runs=40,
        backoff_max_retries=5,
        enabled=True,
        updated_by="ops",
        updated_at=now,
    )
    harness_row = HarnessConfigRow(
        name="goose",
        image="ghcr.io/mchawa/eidos-factory/worker:0.1",
        default_timeout_seconds=1800,
        max_turns_per_stage=40,
        enabled=True,
        updated_by="ops",
        updated_at=now,
    )
    mcp_row = McpServer(
        id=10,
        slug="docs-mcp",
        display_name="Docs MCP",
        transport="streamable_http",
        url="https://mcp.example.com/v1",
        allow_private_host=False,
        auth_header_name="Authorization",
        auth_token_env="MCP_TOKEN",
        risk_level="read_only",
        declared_tools=["search"],
        version=1,
        enabled=True,
        created_at=now,
        updated_at=now,
    )
    mcp_rev = AgentProfileRevision(
        id=1,
        entity_kind="mcp_server",
        entity_id=10,
        version=1,
        snapshot={
            "display_name": "Docs MCP",
            "transport": "streamable_http",
            "url": "https://mcp.example.com/v1",
            "allow_private_host": False,
            "auth_header_name": "Authorization",
            "auth_token_env": "MCP_TOKEN",
            "risk_level": "read_only",
            "declared_tools": ["search"],
            "enabled": True,
        },
        change_summary="Initial",
        changed_by="ops",
        created_at=now,
    )
    agent_row = AgentProfile(
        id=20,
        slug="sec-reviewer",
        display_name="Security Reviewer",
        role="reviewer",
        harness_name="goose",
        provider_name="openai",
        model="gpt-5",
        max_concurrent_runs=10,
        prompt_body="Review diffs carefully.",
        allowed_builtins=["read_file"],
        allowed_tool_kinds=["read"],
        version=1,
        enabled=True,
        created_at=now,
        updated_at=now,
    )
    agent_mcp_row = AgentProfileMcp(agent_profile_id=20, mcp_server_id=10, allowed_tools=["search"])
    agent_rev = AgentProfileRevision(
        id=2,
        entity_kind="agent_profile",
        entity_id=20,
        version=1,
        snapshot={
            "display_name": "Security Reviewer",
            "role": "reviewer",
            "harness_name": "goose",
            "provider_name": "openai",
            "model": "gpt-5",
            "max_concurrent_runs": 10,
            "prompt_body": "Review diffs carefully.",
            "allowed_builtins": ["read_file"],
            "allowed_tool_kinds": ["read"],
            "enabled": True,
            "mcps": [{"mcp_server_id": 10, "allowed_tools": ["search"]}],
        },
        change_summary="Initial",
        changed_by="ops",
        created_at=now,
    )
    alloc_row = AllocationRule(
        id=30,
        repo_id=1,
        mode="planned",
        stage="review",
        domain_tag="security",
        label_tag="sec",
        priority=10,
        agent_profile_id=20,
        enabled=True,
        created_at=now,
        updated_at=now,
    )
    lease_row = RuntimeLease(
        lease_id="lease-1",
        provider_name="openai",
        agent_profile_id=20,
        ticket_id=7,
        worker_id="worker-a",
        acquired_at=now,
        heartbeat_at=now,
        expires_at=now,
    )

    async def _run() -> None:
        def _new_store() -> tuple[_FakeSession, PostgresFactoryStateStore]:
            sess = _FakeSession()
            return sess, PostgresFactoryStateStore(session_factory=_session_factory(sess))

        # 1. Factory settings (ensure, get, update with holdout + clear_holdout, empty failure)
        session, pg = _new_store()
        session.scalars = [settings_row]
        assert (await pg.ensure_default_settings(factory_name="eidos-factory", holdout={"cmd": ["pytest"]})).id == 1
        assert any(
            "INSERT INTO factory_settings" in sql and "ON CONFLICT (id) DO NOTHING" in sql
            for sql, _ in session.statements
        )
        assert (await pg.get_factory_settings()) is not None

        mark = len(session.statements)
        await pg.update_factory_settings(
            actor="ops",
            factory_name="factory-2",
            setup_completed=True,
            base_ref="origin/main",
            strict_drift=True,
            fail_on_warnings=False,
            spec_approval={"label": "spec:approved"},
            protected_paths=["eidos/policies/**"],
            merge_policy={"mode": "human"},
            temporal_address="temporal:7233",
            temporal_namespace="default",
            temporal_task_queue="q",
            holdout={"cmd": ["pytest"]},
            allowed_egress_hosts=["api.openai.com"],
        )
        upd_sql, upd_params = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE factory_settings"))
        assert "RETURNING factory_settings" in upd_sql
        assert upd_params["factory_name"] == "factory-2"
        assert upd_params["fail_on_warnings"] is False
        assert upd_params["holdout"] == {"cmd": ["pytest"]}
        assert any(
            "pg_notify" in sql and "settings_updated" in str(params) for sql, params in session.statements[mark:]
        )

        mark = len(session.statements)
        await pg.update_factory_settings(actor="ops", clear_holdout=True)
        _, clr_params = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE factory_settings"))
        assert "holdout" in clr_params and clr_params["holdout"] is None

        session.scalars = []
        assert await pg.get_factory_settings() is None
        with pytest.raises(RuntimeError, match="factory_settings"):
            await pg.ensure_default_settings()

        # 2. Repo update/delete (no-op fetch, field updates, clear flags, not-found, IntegrityError)
        session, pg = _new_store()
        session.scalars = [repo_row]
        assert (await pg.update_repo(1)).id == 1
        assert session.statements[-1][0].startswith("SELECT repos.")

        mark = len(session.statements)
        assert (
            await pg.update_repo(
                1,
                forge="gitlab",
                default_branch="develop",
                enabled=False,
                clone_url="https://gitlab.example.com/a/b.git",
                token_env="GITLAB_TOKEN",
                webhook_secret_env="GITLAB_WEBHOOK_TOKEN",
                api_base_url="https://gitlab.example.com/api/v4",
                actor="ops",
            )
        ).id == 1
        _, r_params = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE repos"))
        assert (
            r_params["forge"] == "gitlab" and r_params["default_branch"] == "develop" and r_params["enabled"] is False
        )
        assert any("pg_notify" in sql and "repo_updated" in str(params) for sql, params in session.statements[mark:])

        mark = len(session.statements)
        await pg.update_repo(
            1, clear_clone_url=True, clear_token_env=True, clear_webhook_secret_env=True, clear_api_base_url=True
        )
        _, r_clr = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE repos"))
        for col_name in ("clone_url", "token_env", "webhook_secret_env", "api_base_url"):
            assert col_name in r_clr and r_clr[col_name] is None

        session.scalars = []
        with pytest.raises(KeyError):
            await pg.update_repo(999)
        with pytest.raises(KeyError):
            await pg.update_repo(999, enabled=False)
        session.rowcount = 1
        mark = len(session.statements)
        assert await pg.delete_repo(1, actor="ops") is True
        assert any(sql.startswith("DELETE FROM repos") for sql, _ in session.statements[mark:])
        assert any("pg_notify" in sql and "repo_updated" in str(params) for sql, params in session.statements[mark:])
        session.rowcount = 0
        assert await pg.delete_repo(999) is False
        session.queue = [_integrity_error("fk_tickets_repo")]
        with pytest.raises(ValueError, match="dependent tickets"):
            await pg.delete_repo(1)
        assert not session.queue

        # 3. Providers (list, get, upsert, delete, IntegrityError)
        session, pg = _new_store()
        session.scalars = [prov_row]
        assert len(await pg.list_providers(include_disabled=False)) == 1
        assert "provider_configs.enabled IS true" in session.statements[-1][0]
        assert (await pg.get_provider("openai")) is not None
        mark = len(session.statements)
        assert (await pg.upsert_provider("openai", api_key_env="OPENAI_API_KEY", actor="ops")).name == "openai"
        assert any(
            "INSERT INTO provider_configs" in sql and "ON CONFLICT (name) DO UPDATE" in sql
            for sql, _ in session.statements[mark:]
        )
        assert any(
            "pg_notify" in sql and "provider_updated" in str(params) for sql, params in session.statements[mark:]
        )
        session.scalars = []
        assert await pg.get_provider("missing") is None
        session.rowcount = 1
        mark = len(session.statements)
        assert await pg.delete_provider("openai", actor="ops") is True
        assert any(sql.startswith("DELETE FROM provider_configs") for sql, _ in session.statements[mark:])
        assert any(
            "pg_notify" in sql and "provider_updated" in str(params) for sql, params in session.statements[mark:]
        )
        session.rowcount = 0
        assert await pg.delete_provider("missing") is False
        session.queue = [_integrity_error("fk_agent_provider")]
        with pytest.raises(ValueError, match="referenced by one or more agent profiles"):
            await pg.delete_provider("openai")
        assert not session.queue

        # 4. Harnesses (ensure, list, get, update, not-found)
        session, pg = _new_store()
        session.scalars = [harness_row]
        assert (await pg.ensure_default_harness(name="goose", image="img:1")).name == "goose"
        assert any(
            "INSERT INTO harness_configs" in sql and "ON CONFLICT (name) DO NOTHING" in sql
            for sql, _ in session.statements
        )
        assert len(await pg.list_harnesses(include_disabled=False)) == 1
        assert "harness_configs.enabled IS true" in session.statements[-1][0]
        assert (await pg.get_harness("goose")) is not None
        mark = len(session.statements)
        assert (
            await pg.update_harness(
                "goose", image="img:2", default_timeout_seconds=900, max_turns_per_stage=20, enabled=True, actor="ops"
            )
        ).name == "goose"
        _, h_params = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE harness_configs"))
        assert h_params["image"] == "img:2" and h_params["default_timeout_seconds"] == 900
        assert any("pg_notify" in sql and "harness_updated" in str(params) for sql, params in session.statements[mark:])
        session.scalars = []
        assert await pg.get_harness("opencode") is None
        with pytest.raises(RuntimeError, match="Failed to seed harness"):
            await pg.ensure_default_harness(name="goose", image="img:1")
        with pytest.raises(KeyError):
            await pg.update_harness("opencode", enabled=False)

        # 5. MCP servers + revisions + rollback
        session, pg = _new_store()
        session.scalars = [mcp_row]
        assert len(await pg.list_mcp_servers(include_disabled=False)) == 1
        assert "mcp_servers.enabled IS true" in session.statements[-1][0]
        assert (await pg.get_mcp_server(10)) is not None
        mark = len(session.statements)
        created_mcp = await pg.create_mcp_server(
            slug="Docs-MCP",
            display_name="Docs MCP",
            transport="streamable_http",
            url="https://mcp.example.com/v1",
            declared_tools=["search"],
            actor="ops",
        )
        assert created_mcp.id == 10
        _, mcp_ins = next(s for s in session.statements[mark:] if s[0].startswith("INSERT INTO mcp_servers"))
        assert mcp_ins["slug"] == "docs-mcp" and mcp_ins["version"] == 1
        assert any(s[0].startswith("INSERT INTO agent_profile_revisions") for s in session.statements[mark:])
        assert any(
            s[0].startswith("INSERT INTO audit_events") and s[1]["event_type"] == "mcp_server_created"
            for s in session.statements[mark:]
        )
        assert any("pg_notify" in sql and "mcp_updated" in str(params) for sql, params in session.statements[mark:])

        session.queue = [_integrity_error("mcp_servers_slug_key")]
        with pytest.raises(ValueError, match="already exists"):
            await pg.create_mcp_server(
                slug="docs-mcp", display_name="D", transport="streamable_http", url="https://mcp.example.com/v1"
            )
        assert not session.queue
        session.queue = [_integrity_error("check_constraint")]
        with pytest.raises(ValueError, match="database constraints"):
            await pg.create_mcp_server(
                slug="docs-mcp", display_name="D", transport="streamable_http", url="https://mcp.example.com/v1"
            )
        assert not session.queue

        mark = len(session.statements)
        assert (
            await pg.update_mcp_server(
                10,
                display_name="Docs v2",
                transport="sse",
                url="https://mcp.example.com/v2",
                allow_private_host=True,
                auth_header_name="X-Auth",
                auth_token_env="MCP_TOKEN_2",
                risk_level="mutating",
                declared_tools=["write"],
                enabled=False,
                actor="ops",
            )
        ).id == 10
        assert any("FOR UPDATE" in sql for sql, _ in session.statements[mark:])
        _, mcp_upd = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE mcp_servers"))
        assert mcp_upd["version"] == 2 and mcp_upd["transport"] == "sse" and mcp_upd["risk_level"] == "mutating"

        mark = len(session.statements)
        await pg.update_mcp_server(10, clear_auth_header=True, clear_auth_token_env=True)
        _, mcp_clr = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE mcp_servers"))
        assert mcp_clr["auth_header_name"] is None and mcp_clr["auth_token_env"] is None

        session.scalars = []
        assert await pg.get_mcp_server(999) is None
        with pytest.raises(KeyError):
            await pg.update_mcp_server(999, display_name="Missing")

        session.scalars = [mcp_rev]
        assert len(await pg.list_revisions("mcp_server", 10)) == 1
        assert "ORDER BY agent_profile_revisions.version DESC" in session.statements[-1][0]

        mark = len(session.statements)
        session.queue = [
            _FakeExecuteResult(scalars=[mcp_row]),
            _FakeExecuteResult(scalars=[mcp_rev]),
            _FakeExecuteResult(scalars=[mcp_row]),
            _FakeExecuteResult(),  # revision insert
            _FakeExecuteResult(),  # audit insert
            _FakeExecuteResult(),  # notify
        ]
        assert (await pg.rollback_mcp_server(10, target_version=1, actor="ops")).id == 10
        assert not session.queue
        assert any("FOR UPDATE" in sql for sql, _ in session.statements[mark:])
        _, rb_mcp = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE mcp_servers"))
        assert rb_mcp["version"] == 2 and rb_mcp["url"] == "https://mcp.example.com/v1"
        assert any(
            s[0].startswith("INSERT INTO audit_events") and s[1]["event_type"] == "mcp_server_rolled_back"
            for s in session.statements[mark:]
        )

        session.queue = [_FakeExecuteResult(scalars=[])]
        with pytest.raises(KeyError, match="not found"):
            await pg.rollback_mcp_server(999, target_version=1)
        assert not session.queue
        session.queue = [_FakeExecuteResult(scalars=[mcp_row]), _FakeExecuteResult(scalars=[])]
        with pytest.raises(KeyError, match="revision"):
            await pg.rollback_mcp_server(10, target_version=99)
        assert not session.queue

        session.scalars = ["docs-mcp"]
        mark = len(session.statements)
        assert await pg.delete_mcp_server(10, actor="ops") is True
        assert any(
            s[0].startswith("INSERT INTO audit_events") and s[1]["event_type"] == "mcp_server_deleted"
            for s in session.statements[mark:]
        )
        session.scalars = []
        assert await pg.delete_mcp_server(999) is False
        session.queue = [_integrity_error("fk_agent_mcp")]
        with pytest.raises(ValueError, match="attached to one or more agent profiles"):
            await pg.delete_mcp_server(10)
        assert not session.queue

        # 6. Agent profiles + MCP bindings + rollback
        session, pg = _new_store()
        session.queue = [_FakeExecuteResult(scalars=[agent_row]), _FakeExecuteResult(scalars=[agent_mcp_row])]
        listed_agents = await pg.list_agent_profiles(include_disabled=False)
        assert not session.queue
        assert "agent_profiles.enabled IS true" in session.statements[-2][0]
        assert len(listed_agents) == 1 and listed_agents[0].mcps[0].mcp_server_id == 10
        session.queue = [_FakeExecuteResult(scalars=[agent_row]), _FakeExecuteResult(scalars=[agent_mcp_row])]
        assert (await pg.get_agent_profile(20)) is not None
        assert not session.queue
        session.queue = [_FakeExecuteResult(scalars=[])]
        assert await pg.get_agent_profile(999) is None
        assert not session.queue
        session.scalars = []
        assert await pg.list_agent_profiles() == []

        session.scalars = [agent_row]
        mark = len(session.statements)
        created_agent = await pg.create_agent_profile(
            slug="Sec-Reviewer",
            display_name="Security Reviewer",
            role="reviewer",
            harness_name="goose",
            provider_name="openai",
            model="gpt-5",
            max_concurrent_runs=10,
            prompt_body="Review diffs carefully.",
            allowed_builtins=["read_file"],
            allowed_tool_kinds=["read"],
            mcps=[AgentMcpBinding(mcp_server_id=10, allowed_tools=("search",))],
            actor="ops",
        )
        assert created_agent.id == 20
        _, ag_ins = next(s for s in session.statements[mark:] if s[0].startswith("INSERT INTO agent_profiles"))
        assert ag_ins["slug"] == "sec-reviewer" and ag_ins["version"] == 1
        assert any(s[0].startswith("DELETE FROM agent_profile_mcps") for s in session.statements[mark:])
        assert any(s[0].startswith("INSERT INTO agent_profile_mcps") for s in session.statements[mark:])
        assert any(
            s[0].startswith("INSERT INTO audit_events") and s[1]["event_type"] == "agent_profile_created"
            for s in session.statements[mark:]
        )

        session.queue = [_integrity_error("agent_profiles_slug_key")]
        with pytest.raises(ValueError, match="already exists"):
            await pg.create_agent_profile(
                slug="sec-reviewer",
                display_name="S",
                role="reviewer",
                harness_name="goose",
                provider_name="openai",
                model="gpt-5",
                max_concurrent_runs=5,
                prompt_body="x",
            )
        assert not session.queue
        session.queue = [_integrity_error("fk_provider")]
        with pytest.raises(ValueError, match="missing harness, provider, or MCP"):
            await pg.create_agent_profile(
                slug="sec-reviewer-2",
                display_name="S",
                role="reviewer",
                harness_name="goose",
                provider_name="missing",
                model="gpt-5",
                max_concurrent_runs=5,
                prompt_body="x",
            )
        assert not session.queue

        session.scalars = [agent_row]
        mark = len(session.statements)
        assert (
            await pg.update_agent_profile(
                20,
                display_name="Sec v2",
                role="builder",
                harness_name="opencode",
                provider_name="anthropic",
                model="claude-sonnet-4-6",
                max_concurrent_runs=5,
                prompt_body="Updated",
                allowed_builtins=["edit"],
                allowed_tool_kinds=["write"],
                mcps=[AgentMcpBinding(mcp_server_id=10, allowed_tools=("search",))],
                enabled=False,
                actor="ops",
            )
        ).id == 20
        assert any("FOR UPDATE" in sql for sql, _ in session.statements[mark:])
        _, ag_upd = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE agent_profiles"))
        assert ag_upd["version"] == 2 and ag_upd["harness_name"] == "opencode" and ag_upd["enabled"] is False

        # Update without mcps loads existing bindings and clears provider/model to NULL
        mark = len(session.statements)
        session.queue = [
            _FakeExecuteResult(scalars=[agent_row]),
            _FakeExecuteResult(scalars=[agent_row]),
            _FakeExecuteResult(scalars=[agent_mcp_row]),
            _FakeExecuteResult(),  # revision
            _FakeExecuteResult(),  # audit
            _FakeExecuteResult(),  # notify
        ]
        cleared_ag = await pg.update_agent_profile(20, clear_provider=True, clear_model=True)
        assert not session.queue
        assert cleared_ag.mcps[0].mcp_server_id == 10
        _, ag_clr = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE agent_profiles"))
        assert ag_clr["provider_name"] is None and ag_clr["model"] is None

        session.queue = [_FakeExecuteResult(scalars=[])]
        with pytest.raises(KeyError):
            await pg.update_agent_profile(999, display_name="Missing")
        assert not session.queue
        session.queue = [_FakeExecuteResult(scalars=[agent_row]), _integrity_error("unique constraint")]
        with pytest.raises(ValueError, match="uniqueness"):
            await pg.update_agent_profile(20, display_name="Dup")
        assert not session.queue
        session.queue = [_FakeExecuteResult(scalars=[agent_row]), _integrity_error("fk_harness")]
        with pytest.raises(ValueError, match="missing harness"):
            await pg.update_agent_profile(20, provider_name="missing")
        assert not session.queue

        # rollback_agent_profile: success, missing agent, missing rev, IntegrityError
        mark = len(session.statements)
        session.queue = [
            _FakeExecuteResult(scalars=[agent_row]),
            _FakeExecuteResult(scalars=[agent_rev]),
            _FakeExecuteResult(scalars=[agent_row]),
            _FakeExecuteResult(),  # delete mcps
            _FakeExecuteResult(),  # insert mcp
            _FakeExecuteResult(),  # revision
            _FakeExecuteResult(),  # audit
            _FakeExecuteResult(),  # notify
        ]
        rb_agent = await pg.rollback_agent_profile(20, target_version=1, actor="ops")
        assert not session.queue
        assert rb_agent.id == 20 and rb_agent.mcps[0].mcp_server_id == 10
        assert any("FOR UPDATE" in sql for sql, _ in session.statements[mark:])
        _, rb_ag_upd = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE agent_profiles"))
        assert rb_ag_upd["version"] == 2 and rb_ag_upd["model"] == "gpt-5"
        assert any(
            s[0].startswith("INSERT INTO audit_events") and s[1]["event_type"] == "agent_profile_rolled_back"
            for s in session.statements[mark:]
        )

        session.queue = [_FakeExecuteResult(scalars=[])]
        with pytest.raises(KeyError, match="not found"):
            await pg.rollback_agent_profile(999, target_version=1)
        assert not session.queue
        session.queue = [_FakeExecuteResult(scalars=[agent_row]), _FakeExecuteResult(scalars=[])]
        with pytest.raises(KeyError, match="revision"):
            await pg.rollback_agent_profile(20, target_version=99)
        assert not session.queue
        session.queue = [
            _FakeExecuteResult(scalars=[agent_row]),
            _FakeExecuteResult(scalars=[agent_rev]),
            _integrity_error("fk_missing"),
        ]
        with pytest.raises(ValueError, match="Cannot rollback"):
            await pg.rollback_agent_profile(20, target_version=1)
        assert not session.queue

        session.scalars = ["sec-reviewer"]
        mark = len(session.statements)
        assert await pg.delete_agent_profile(20, actor="ops") is True
        assert any(
            s[0].startswith("INSERT INTO audit_events") and s[1]["event_type"] == "agent_profile_deleted"
            for s in session.statements[mark:]
        )
        session.scalars = []
        assert await pg.delete_agent_profile(999) is False
        session.queue = [_integrity_error("fk_allocations")]
        with pytest.raises(ValueError, match="allocation rules"):
            await pg.delete_agent_profile(20)
        assert not session.queue

        # 7. Allocation rules (list, get, create, update, delete, errors)
        session, pg = _new_store()
        session.scalars = [alloc_row]
        assert len(await pg.list_allocation_rules(stage="review", repo_id=1, include_disabled=False)) == 1
        list_alloc_sql, list_alloc_params = session.statements[-1]
        assert "allocation_rules.enabled IS true" in list_alloc_sql
        assert "allocation_rules.stage =" in list_alloc_sql and "allocation_rules.repo_id =" in list_alloc_sql
        assert list_alloc_params["stage_1"] == "review" and list_alloc_params["repo_id_1"] == 1
        assert (await pg.get_allocation_rule(30)) is not None

        mark = len(session.statements)
        assert (
            await pg.create_allocation_rule(
                repo_id=1,
                mode="planned",
                stage="review",
                domain_tag="security",
                label_tag="sec",
                priority=10,
                agent_profile_id=20,
                actor="ops",
            )
        ).id == 30
        assert any(s[0].startswith("INSERT INTO allocation_rules") for s in session.statements[mark:])
        assert any(
            "pg_notify" in sql and "allocation_updated" in str(params) for sql, params in session.statements[mark:]
        )

        session.queue = [_integrity_error("fk_agent")]
        with pytest.raises(KeyError, match="not found"):
            await pg.create_allocation_rule(
                repo_id=1, mode=None, stage="review", domain_tag=None, label_tag=None, priority=1, agent_profile_id=999
            )
        assert not session.queue

        session.scalars = [alloc_row]
        mark = len(session.statements)
        assert (
            await pg.update_allocation_rule(
                30,
                repo_id=1,
                mode="direct",
                stage="build",
                domain_tag="core",
                label_tag="bug",
                priority=5,
                agent_profile_id=20,
                enabled=False,
                actor="ops",
            )
        ).id == 30
        _, al_upd = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE allocation_rules"))
        assert al_upd["stage"] == "build" and al_upd["priority"] == 5 and al_upd["enabled"] is False

        mark = len(session.statements)
        await pg.update_allocation_rule(
            30, clear_repo=True, clear_mode=True, clear_domain_tag=True, clear_label_tag=True
        )
        _, al_clr = next(s for s in session.statements[mark:] if s[0].startswith("UPDATE allocation_rules"))
        for col_name in ("repo_id", "mode", "domain_tag", "label_tag"):
            assert col_name in al_clr and al_clr[col_name] is None

        session.scalars = []
        assert await pg.get_allocation_rule(999) is None
        with pytest.raises(KeyError):
            await pg.update_allocation_rule(999, priority=1)
        session.queue = [_integrity_error("fk_agent")]
        with pytest.raises(KeyError, match="not found"):
            await pg.update_allocation_rule(30, agent_profile_id=999)
        assert not session.queue
        session.rowcount = 1
        mark = len(session.statements)
        assert await pg.delete_allocation_rule(30, actor="ops") is True
        assert any(s[0].startswith("DELETE FROM allocation_rules") for s in session.statements[mark:])
        assert any(
            "pg_notify" in sql and "allocation_updated" in str(params) for sql, params in session.statements[mark:]
        )
        session.rowcount = 0
        assert await pg.delete_allocation_rule(999) is False

        # 8. Runtime leases (list, acquire validation + lock ordering + all cap branches, heartbeat, release)
        session, pg = _new_store()
        session.scalars = [lease_row]
        assert len(await pg.list_active_runtime_leases()) == 1
        assert "runtime_leases.expires_at > now()" in session.statements[-1][0]

        with pytest.raises(ValueError, match="non-empty"):
            await pg.acquire_runtime_lease("", provider_name="openai", provider_max_concurrent=5, worker_id="w1")
        with pytest.raises(ValueError, match="ttl_seconds"):
            await pg.acquire_runtime_lease(
                "l1", provider_name="openai", provider_max_concurrent=5, worker_id="w1", ttl_seconds=0
            )
        assert (
            await pg.acquire_runtime_lease("l1", provider_name="openai", provider_max_concurrent=0, worker_id="w1")
            is False
        )
        assert (
            await pg.acquire_runtime_lease(
                "l1",
                provider_name="openai",
                provider_max_concurrent=5,
                worker_id="w1",
                agent_profile_id=20,
                agent_max_concurrent=0,
            )
            is False
        )

        # Re-acquire same lease by same worker -> refreshes heartbeat; by different worker -> False
        mark = len(session.statements)
        session.queue = [
            _FakeExecuteResult(),  # lock global
            _FakeExecuteResult(),  # lock provider
            _FakeExecuteResult(),  # delete expired
            _FakeExecuteResult(scalars=[lease_row]),  # existing
            _FakeExecuteResult(),  # update heartbeat
        ]
        assert (
            await pg.acquire_runtime_lease(
                "lease-1", provider_name="openai", provider_max_concurrent=5, worker_id="worker-a"
            )
            is True
        )
        assert not session.queue
        assert any(s[0].startswith("UPDATE runtime_leases") and s[1]["ttl"] == 120.0 for s in session.statements[mark:])

        session.queue = [
            _FakeExecuteResult(),
            _FakeExecuteResult(),
            _FakeExecuteResult(),
            _FakeExecuteResult(scalars=[lease_row]),
        ]
        assert (
            await pg.acquire_runtime_lease(
                "lease-1", provider_name="openai", provider_max_concurrent=5, worker_id="worker-b"
            )
            is False
        )
        assert not session.queue

        # Global ceiling reached (provider_max_concurrent=20 > ceiling=10 so ONLY global ceiling triggers False)
        mark = len(session.statements)
        session.queue = [
            _FakeExecuteResult(),
            _FakeExecuteResult(),
            _FakeExecuteResult(),
            _FakeExecuteResult(scalars=[]),
            _FakeExecuteResult(scalar_one=10),
        ]
        assert (
            await pg.acquire_runtime_lease(
                "lease-2", provider_name="openai", provider_max_concurrent=20, worker_id="w1", ceiling=10
            )
            is False
        )
        assert not session.queue
        global_count_sql = session.statements[mark + 4][0]
        assert "count(*)" in global_count_sql.lower() and "provider_name" not in global_count_sql

        # Effective provider cap = min(provider_max_concurrent=20, ceiling=5) = 5 (global=4 < 5, provider=5 >= 5 -> False)
        mark = len(session.statements)
        session.queue = [
            _FakeExecuteResult(),
            _FakeExecuteResult(),
            _FakeExecuteResult(),
            _FakeExecuteResult(scalars=[]),
            _FakeExecuteResult(scalar_one=4),  # global < ceiling=5
            _FakeExecuteResult(scalar_one=5),  # provider >= eff_provider_cap=5
        ]
        assert (
            await pg.acquire_runtime_lease(
                "lease-2", provider_name="openai", provider_max_concurrent=20, worker_id="w1", ceiling=5
            )
            is False
        )
        assert not session.queue
        assert "runtime_leases.provider_name =" in session.statements[mark + 5][0]

        # Agent cap reached -> False
        mark = len(session.statements)
        session.queue = [
            _FakeExecuteResult(),  # lock global
            _FakeExecuteResult(),  # lock provider
            _FakeExecuteResult(),  # lock agent
            _FakeExecuteResult(),  # delete expired
            _FakeExecuteResult(scalars=[]),  # existing
            _FakeExecuteResult(scalar_one=1),  # global count
            _FakeExecuteResult(scalar_one=1),  # provider count
            _FakeExecuteResult(scalar_one=2),  # agent count == cap
        ]
        assert (
            await pg.acquire_runtime_lease(
                "lease-2",
                provider_name="openai",
                provider_max_concurrent=5,
                worker_id="w1",
                agent_profile_id=20,
                agent_max_concurrent=2,
                ceiling=10,
            )
            is False
        )
        assert not session.queue
        assert "runtime_leases.agent_profile_id =" in session.statements[mark + 7][0]

        # Full happy-path acquire: verify strict deadlock-free advisory lock ordering, INSERT params, and pg_notify
        mark = len(session.statements)
        session.queue = [
            _FakeExecuteResult(),  # lock global
            _FakeExecuteResult(),  # lock provider
            _FakeExecuteResult(),  # lock agent
            _FakeExecuteResult(),  # delete expired
            _FakeExecuteResult(scalars=[]),  # existing
            _FakeExecuteResult(scalar_one=0),  # global count
            _FakeExecuteResult(scalar_one=0),  # provider count
            _FakeExecuteResult(scalar_one=0),  # agent count
            _FakeExecuteResult(),  # INSERT runtime_leases
            _FakeExecuteResult(),  # pg_notify lease_changed
        ]
        assert (
            await pg.acquire_runtime_lease(
                "lease-3",
                provider_name="openai",
                provider_max_concurrent=5,
                worker_id="w1",
                agent_profile_id=20,
                agent_max_concurrent=2,
                ceiling=10,
                ticket_id=7,
                ttl_seconds=90,
            )
            is True
        )
        assert not session.queue
        acq_stmts = session.statements[mark:]
        lock_order = [params["lock_key"] for sql, params in acq_stmts if "pg_advisory_xact_lock" in sql]
        assert lock_order == ["runtime_leases:global", "runtime_leases:provider:openai", "runtime_leases:agent:20"]
        assert any(sql.startswith("DELETE FROM runtime_leases") for sql, _ in acq_stmts)
        ins_sql, ins_params = next(s for s in acq_stmts if s[0].startswith("INSERT INTO runtime_leases"))
        assert "make_interval(secs => %(ttl)s)" in ins_sql
        assert ins_params == {
            "lid": "lease-3",
            "pname": "openai",
            "aid": 20,
            "tid": 7,
            "wid": "w1",
            "ttl": 90.0,
        }
        assert any(
            "pg_notify" in sql and "lease_changed" in str(params) and "acquired" in str(params)
            for sql, params in acq_stmts
        )

        with pytest.raises(ValueError, match="ttl_seconds"):
            await pg.heartbeat_runtime_lease("lease-3", worker_id="w1", ttl_seconds=0)
        mark = len(session.statements)
        session.rowcount = 1
        assert await pg.heartbeat_runtime_lease("lease-3", worker_id="w1", ttl_seconds=60) is True
        hb_sql, hb_params = session.statements[mark]
        assert "WHERE lease_id = %(lid)s AND worker_id = %(wid)s AND expires_at > now()" in hb_sql
        assert hb_params == {"lid": "lease-3", "wid": "w1", "ttl": 60.0}
        session.rowcount = 0
        assert await pg.heartbeat_runtime_lease("lease-3", worker_id="w1") is False

        mark = len(session.statements)
        session.tuple_rows = [("openai", 20)]
        assert await pg.release_runtime_lease("lease-3", worker_id="w1") is True
        rel_sql, rel_params = next(
            s for s in session.statements[mark:] if s[0].startswith("DELETE FROM runtime_leases")
        )
        assert "runtime_leases.worker_id =" in rel_sql and "RETURNING runtime_leases.provider_name" in rel_sql
        assert rel_params["worker_id_1"] == "w1"
        assert any(
            "pg_notify" in sql and "lease_changed" in str(params) and "released" in str(params)
            for sql, params in session.statements[mark:]
        )
        session.tuple_rows = []
        assert await pg.release_runtime_lease("missing") is False

    asyncio.run(_run())
