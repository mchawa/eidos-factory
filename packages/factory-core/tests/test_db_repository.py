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


class _FakeExecuteResult:
    def __init__(
        self,
        *,
        rows: list[dict[str, Any]] | None = None,
        scalars: list[Any] | None = None,
        scalar_one: Any = None,
        rowcount: int = 2,
    ) -> None:
        self._rows = rows or []
        self._scalars = scalars or []
        self._scalar_one = scalar_one
        self.rowcount = rowcount

    def mappings(self) -> _FakeMappingResult:
        return _FakeMappingResult(self._rows)

    def scalars(self) -> _FakeScalarResult:
        return _FakeScalarResult(self._scalars)

    def scalar_one(self) -> Any:
        return self._scalar_one


class _FakeSession:
    def __init__(self) -> None:
        self.statements: list[tuple[str, dict[str, Any]]] = []
        self.added: list[Any] = []
        self.rows: list[dict[str, Any]] = []
        self.scalars: list[Any] = []
        self.scalar_one: Any = 7
        self.rowcount: int = 2
        self.tx_events: list[str] = []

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
        return _FakeExecuteResult(
            rows=self.rows,
            scalars=self.scalars,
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
