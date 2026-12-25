"""Tests for FactoryStateStore implementations (in-memory and SQLModel/Psycopg v3 Postgres store)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from eidos_factory.db import (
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
        ok = await store.try_acquire_locks(1, 11, [LockRequest("entity_blast_radius", "CMP-B", "read_guard")])
        assert ok.acquired is True
        disjoint_sql, disjoint_params = session.statements[-1]
        assert disjoint_sql.startswith("INSERT INTO delta_locks")
        assert disjoint_params["lock_state_m0"] == "held"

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
        from eidos_factory.db import Ticket

        session.rows = [
            {
                "id": 1,
                "slug": "mchawa/demo",
                "forge": "github",
                "default_branch": "main",
                "internal_remote_url": None,
                "created_at": now,
            }
        ]
        reg_repo = await store.register_repo("MCHAWA/Demo", "github")
        assert reg_repo.id == 1 and reg_repo.slug == "mchawa/demo"
        reg_sql, reg_params = session.statements[-1]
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
    from eidos_factory.db import repository as repo_mod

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
