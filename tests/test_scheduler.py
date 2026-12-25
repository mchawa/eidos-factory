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


def test_spec_allocator_produces_unique_repo_scoped_ids(tmp_path) -> None:
    """Verify INV-SPEC-ALLOC-UNIQUE: parallel allocations never collide, stay repo-scoped, and seed brownfield IDs."""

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

        # Brownfield seeding scans active + archive/ files and never moves an already higher counter backward.
        eidos_dir = tmp_path / "eidos"
        (eidos_dir / "deltas" / "archive").mkdir(parents=True)
        (eidos_dir / "explorations" / "archive").mkdir(parents=True)
        (eidos_dir / "deltas" / "dlt-2026-042-feature-abcd.md").write_text("---\n---\n", encoding="utf-8")
        (eidos_dir / "deltas" / "archive" / "dlt-2026-099-archived-ef01.md").write_text("---\n---\n", encoding="utf-8")
        (eidos_dir / "explorations" / "archive" / "exp-2026-007-spike.md").write_text("---\n---\n", encoding="utf-8")
        (eidos_dir / "deltas" / "readme.md").write_text("ignored\n", encoding="utf-8")

        # Ignore wrong-prefix files, seq==0, oversized >9-digit sequences, symlinked files/subdirs, and handle multi-year files.
        (eidos_dir / "deltas" / "exp-2026-999-wrong-dir.md").write_text("---\n---\n", encoding="utf-8")
        (eidos_dir / "deltas" / "dlt-2026-000-zero.md").write_text("---\n---\n", encoding="utf-8")
        (eidos_dir / "deltas" / "dlt-2026-999999999999-huge.md").write_text("---\n---\n", encoding="utf-8")
        (eidos_dir / "deltas" / "dlt-2025-012-older-year.md").write_text("---\n---\n", encoding="utf-8")
        outside_dir = tmp_path / "outside_specs"
        outside_dir.mkdir()
        outside_file = outside_dir / "dlt-2026-777-escape.md"
        outside_file.write_text("---\n---\n", encoding="utf-8")
        (eidos_dir / "deltas" / "dlt-2026-777-symlink.md").symlink_to(outside_file)
        (eidos_dir / "deltas" / "linked_sub").symlink_to(outside_dir)

        seeded = await allocator.seed_from_existing_specs(1, eidos_dir)
        assert seeded == {("DLT", 2025): 12, ("DLT", 2026): 99, ("EXP", 2026): 7}
        assert await allocator.allocate(1, "DLT", year=2025) == "DLT-2025-013"
        assert await allocator.allocate(1, "DLT", year=2026) == "DLT-2026-100"
        assert await allocator.allocate(1, "EXP", year=2026) == "EXP-2026-008"
        # Re-seeding with lower brownfield max never rewinds allocated sequence.
        seeded_again = await allocator.seed_from_existing_specs(1, eidos_dir)
        assert seeded_again == {("DLT", 2025): 13, ("DLT", 2026): 100, ("EXP", 2026): 8}
        assert await allocator.allocate(1, "DLT", year=2026) == "DLT-2026-101"

        # Missing or symlinked eidos_dir / subdir returns empty without escaping.
        assert await allocator.seed_from_existing_specs(1, tmp_path / "does_not_exist") == {}
        linked_eidos = tmp_path / "eidos_linked"
        linked_eidos.mkdir()
        (linked_eidos / "deltas").symlink_to(outside_dir)
        assert await allocator.seed_from_existing_specs(1, linked_eidos) == {}

        with pytest.raises(ValueError, match="Invalid spec allocation year"):
            await allocator.allocate(1, "DLT", year=1999)
        with pytest.raises(ValueError, match="Invalid spec allocation year"):
            await allocator.allocate(1, "DLT", year=True)
        for bad_min in (0, True, 2_147_483_647):
            with pytest.raises(ValueError, match="min_seq"):
                await store.advance_spec_seq(1, "DLT", 2026, bad_min)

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

        # Wave selection picks highest priority disjoint subset (handling shared read_guards and write conflicts)
        held = await manager.list_active(1)
        candidates = [
            WaveCandidate(
                ticket_id=201,
                priority=10,
                created_order=1,
                locks=(
                    LockRequest("entity_direct", "CMP-X", "modify"),
                    LockRequest("entity_blast_radius", "DOM-R", "read_guard"),
                ),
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
                ticket_id=204,
                priority=40,
                created_order=4,
                locks=(
                    LockRequest("entity_direct", "CMP-Y", "add"),
                    LockRequest("entity_blast_radius", "DOM-R", "read_guard"),
                ),
            ),
            WaveCandidate(
                ticket_id=205,
                priority=50,
                created_order=5,
                locks=(LockRequest("entity_direct", "DOM-R", "modify"),),
            ),
        ]
        wave = manager.select_ready_wave(candidates, max_batch_size=5, held_locks=held)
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
        with pytest.raises(ValueError, match="max_batch_size"):
            manager.select_ready_wave(candidates, max_batch_size=True)

    asyncio.run(_run())
