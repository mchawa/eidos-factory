"""Tests for centralized spec ID allocation, single-repo conflict locks, and wave planning."""

from __future__ import annotations

import asyncio

import pytest

from eidos_factory.db import InMemoryFactoryStateStore, LockRequest
from eidos_factory.scheduler import (
    LockManager,
    SpecIdAllocator,
    WaveCandidate,
    build_lock_requests,
)


def test_spec_allocator_produces_unique_repo_scoped_ids() -> None:
    """Verify INV-SPEC-ALLOC-UNIQUE: parallel allocations never collide and stay repo-scoped."""

    async def _run() -> None:
        store = InMemoryFactoryStateStore()
        allocator = SpecIdAllocator(store)
        repo1_ids = await asyncio.gather(*(allocator.allocate(1, "DLT", year=2026) for _ in range(25)))
        repo2_id = await allocator.allocate(2, "DLT", year=2026)
        exp_id = await allocator.allocate(1, "EXP", year=2026)

        assert len(set(repo1_ids)) == 25
        assert sorted(repo1_ids)[0] == "DLT-2026-001"
        assert sorted(repo1_ids)[-1] == "DLT-2026-025"
        assert repo2_id == "DLT-2026-001"
        assert exp_id == "EXP-2026-001"

        with pytest.raises(ValueError, match="Invalid spec allocation year"):
            await allocator.allocate(1, "DLT", year=1999)

    asyncio.run(_run())


def test_lock_manager_disjoint_writes_and_wave_selection() -> None:
    """Verify INV-LOCK-DISJOINT-WRITE: serialize overlapping writes while permitting concurrent read_guard locks."""

    async def _run() -> None:
        store = InMemoryFactoryStateStore()
        manager = LockManager(store)

        reqs_a = build_lock_requests(
            mutations=[{"operation": "modify", "target": "CMP-LEDGER"}],
            blast_radius_ids=["CMP-LEDGER", "CNT-BILLING"],
            file_paths=["./src/billing/ledger.py"],
        )
        reqs_b = build_lock_requests(
            mutations=[{"operation": "modify", "target": "CMP-LEDGER"}],
            blast_radius_ids=["CNT-SHARED"],
        )
        reqs_c = build_lock_requests(
            mutations=[{"operation": "add", "target": "CMP-INVOICE"}],
            blast_radius_ids=["CNT-BILLING", " "],
        )

        # Ticket 1 acquires write on CMP-LEDGER + read_guard on CNT-BILLING
        res1 = await manager.acquire(1, 101, reqs_a)
        assert res1.acquired is True

        # Ticket 2 collides on write CMP-LEDGER
        res2 = await manager.acquire(1, 102, reqs_b)
        assert res2.acquired is False
        assert res2.conflicting_ticket_ids == (101,)
        assert res2.conflicting_scope_keys == ("CMP-LEDGER",)

        # Ticket 3 writes disjoint CMP-INVOICE and shares only read_guard on CNT-BILLING
        res3 = await manager.acquire(1, 103, reqs_c)
        assert res3.acquired is True

        # Read-guard vs direct write conflicts too
        res4 = await manager.acquire(1, 104, [LockRequest("entity_direct", "CNT-BILLING", "modify")])
        assert res4.acquired is False
        assert res4.conflicting_ticket_ids == (101, 103)

        # Wave selection picks highest priority disjoint subset
        held = await manager.list_active(1)
        candidates = [
            WaveCandidate(
                ticket_id=201, priority=10, created_order=1, locks=(LockRequest("entity_direct", "CMP-X", "modify"),)
            ),
            WaveCandidate(
                ticket_id=202, priority=20, created_order=2, locks=(LockRequest("entity_direct", "CMP-X", "modify"),)
            ),
            WaveCandidate(
                ticket_id=203,
                priority=30,
                created_order=3,
                locks=(LockRequest("entity_direct", "CMP-LEDGER", "modify"),),
            ),
            WaveCandidate(
                ticket_id=204, priority=40, created_order=4, locks=(LockRequest("entity_direct", "CMP-Y", "add"),)
            ),
        ]
        wave = manager.select_ready_wave(candidates, max_batch_size=2, held_locks=held)
        assert [c.ticket_id for c in wave] == [201, 204]

        # Releasing ticket 101 allows ticket 102 to acquire
        await manager.release(1, 101)
        res2_retry = await manager.acquire(1, 102, reqs_b)
        assert res2_retry.acquired is True

        with pytest.raises(ValueError, match="Unsupported mutation operation"):
            build_lock_requests(mutations=[{"operation": "read_guard", "target": "CMP-X"}])
        for bad_path in ("../escape.py", "src//a.py", "src/./a.py", ".", "src/a\x00b.py", "/etc/passwd"):
            with pytest.raises(ValueError, match=r"Unsafe or non-canonical|Unsafe or empty|control character"):
                build_lock_requests(file_paths=[bad_path])
        with pytest.raises(ValueError, match="max_batch_size"):
            manager.select_ready_wave(candidates, max_batch_size=0)

    asyncio.run(_run())
