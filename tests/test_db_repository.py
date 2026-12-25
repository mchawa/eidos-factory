"""Tests for FactoryStateStore implementations (in-memory and Postgres SQL adapter)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from eidos_factory.db import (
    InMemoryFactoryStateStore,
    LockRequest,
    PostgresFactoryStateStore,
    TicketRecord,
)


class _FakeConn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, tuple[Any, ...]]] = []
        self.fetch_rows: list[dict[str, Any]] = []
        self.fetchrow_result: dict[str, Any] | None = None
        self.fetchval_result: Any = 7
        self.execute_status: str = "UPDATE 2"

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None, None]:
        self.calls.append(("tx", "BEGIN", ()))
        yield
        self.calls.append(("tx", "COMMIT", ()))

    async def execute(self, query: str, *args: Any) -> str:
        self.calls.append(("execute", query, args))
        return self.execute_status

    async def fetch(self, query: str, *args: Any) -> Sequence[dict[str, Any]]:
        self.calls.append(("fetch", query, args))
        return self.fetch_rows

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        self.calls.append(("fetchrow", query, args))
        return self.fetchrow_result

    async def fetchval(self, query: str, *args: Any) -> Any:
        self.calls.append(("fetchval", query, args))
        return self.fetchval_result


class _FakePool:
    def __init__(self, conn: _FakeConn) -> None:
        self.conn = conn

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[_FakeConn, None]:
        yield self.conn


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


def test_postgres_store_sql_and_advisory_locking() -> None:
    """Verify PostgresFactoryStateStore issues UNNEST-batched SQL, domain advisory locks, and KeyError on UPDATE 0."""

    async def _run() -> None:
        conn = _FakeConn()
        store = PostgresFactoryStateStore(_FakePool(conn))

        seq = await store.allocate_spec_seq(1, "DLT", 2026)
        assert seq == 7
        assert any("spec_allocations" in q and args == (1, "DLT", 2026) for _, q, args in conn.calls)

        # Empty locks short-circuit
        assert (await store.try_acquire_locks(1, 10, [])).acquired is True

        # Overlapping write vs read_guard conflicts and uses UNNEST + hashtextextended advisory lock
        conn.fetch_rows = [{"ticket_id": 2, "scope_key": "CMP-A", "operation": "read_guard"}]
        conflict = await store.try_acquire_locks(
            1,
            10,
            [LockRequest("entity_direct", "CMP-A", "modify"), LockRequest("entity_direct", "CMP-A", "read_guard")],
        )
        assert conflict.acquired is False
        assert conflict.conflicting_ticket_ids == (2,)
        assert conflict.conflicting_scope_keys == ("CMP-A",)
        assert any("hashtextextended" in q and args == ("eidos-factory:delta_locks:1",) for _, q, args in conn.calls)
        upsert_call = next(c for c in conn.calls if "UNNEST" in c[1])
        assert upsert_call[2][4] == ["modify"]
        assert upsert_call[2][5] == "declared"
        assert "WHERE NOT (delta_locks.lock_state = 'held' AND EXCLUDED.lock_state = 'declared')" in upsert_call[1]

        # Disjoint read_guard acquires held
        conn.fetch_rows = [{"ticket_id": 2, "scope_key": "CMP-B", "operation": "read_guard"}]
        ok = await store.try_acquire_locks(1, 11, [LockRequest("entity_blast_radius", "CMP-B", "read_guard")])
        assert ok.acquired is True

        assert await store.release_locks(1, 11) == 2

        now = datetime.now(UTC)
        conn.fetch_rows = [
            {
                "repo_id": 1,
                "ticket_id": 2,
                "scope_kind": "entity_direct",
                "scope_key": "CMP-A",
                "operation": "modify",
                "lock_state": "held",
                "updated_at": now,
            }
        ]
        active = await store.list_active_locks(1)
        assert len(active) == 1 and active[0].scope_key == "CMP-A"

        await store.record_ticket_approval(10, approved_contract_hash="FF" * 32, approved_by="alice", approved_at=now)
        approval_call = next(c for c in conn.calls if "approved_contract_hash" in c[1])
        assert approval_call[2] == (10, "ff" * 32, "alice", now)

        await store.update_ticket_state(10, "building")
        state_call = next(c for c in conn.calls if "SET state =" in c[1])
        assert state_call[2] == (10, "building")

        await store.append_audit_event(ticket_id=10, actor="alice", event_type="approved", payload={"ok": True})
        assert any("audit_events" in q for _, q, _ in conn.calls)

        conn.fetchrow_result = {"id": 10, "approved_contract_hash": "ab" * 32, "base_commit_sha": "deadbeef"}
        assert await store.find_waiting_ticket_by_pr(1, 42, head_sha="DEADBEEF") == (10, "ab" * 32)
        assert await store.find_waiting_ticket_by_pr(1, 42, head_sha="cafebabe") is None
        lookup_call = next(c for c in conn.calls if c[0] == "fetchrow")
        assert lookup_call[2] == (1, 42)
        assert "ORDER BY updated_at DESC, id DESC" in lookup_call[1]

        conn.fetchrow_result = None
        assert await store.find_waiting_ticket_by_pr(1, 999) is None

        conn.execute_status = "UPDATE 0"
        with pytest.raises(KeyError):
            await store.update_ticket_state(999, "failed")
        with pytest.raises(KeyError):
            await store.record_ticket_approval(999, approved_contract_hash="0" * 64, approved_by="bob")

    asyncio.run(_run())
