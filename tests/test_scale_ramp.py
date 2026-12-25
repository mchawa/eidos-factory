"""Synthetic 100-ticket mixed-wave simulation validating locking, IDs, bisection, and ramp metrics."""

from __future__ import annotations

import asyncio

from eidos_factory.db import InMemoryFactoryStateStore, LockRequest
from eidos_factory.metrics import (
    TicketMetricSample,
    WaveCircuitBreaker,
    compute_readiness_metrics,
    evaluate_ramp_gate,
)
from eidos_factory.scheduler import LockManager, SpecIdAllocator, WaveBisectCoordinator, WaveCandidate


def test_100_ticket_mixed_wave_and_ramp_simulation() -> None:
    """Verify INV-SCALE-100-TICKET-WAVE: 100 mixed tickets, zero ID/lock collisions, culprit isolation, and ramp gate."""

    async def _run() -> None:
        store = InMemoryFactoryStateStore()
        allocator = SpecIdAllocator(store)
        locks = LockManager(store)

        # Allocate 100 unique DLT-2026-NNN IDs concurrently
        allocated = await asyncio.gather(*(allocator.allocate(1, "DLT", year=2026) for _ in range(100)))
        assert len(set(allocated)) == 100
        assert min(allocated) == "DLT-2026-001"
        assert max(allocated) == "DLT-2026-100"

        # 80 disjoint tickets (own unique CMP-D-i) + 20 colliding tickets sharing 4 hot scopes (5 per scope)
        candidates: list[WaveCandidate] = []
        for idx in range(1, 101):
            if idx <= 80:
                reqs = (LockRequest("entity_direct", f"CMP-D-{idx:03d}", "modify"),)
            else:
                hot_group = (idx - 81) % 4
                reqs = (LockRequest("entity_direct", f"CMP-HOT-{hot_group}", "modify"),)
            candidates.append(WaveCandidate(ticket_id=idx, priority=100, created_order=idx, locks=reqs))

        selected = locks.select_ready_wave(candidates, max_batch_size=100)
        selected_ids = {cand.ticket_id for cand in selected}
        deferred = [cand for cand in candidates if cand.ticket_id not in selected_ids]
        assert len(selected) == 84  # 80 disjoint + 1 winner per each of 4 hot scopes
        assert len(deferred) == 16

        # Acquire held locks for all 84 selected tickets; verify zero overlapping write scopes
        seen_scopes: set[str] = set()
        for cand in selected:
            res = await locks.acquire(1, cand.ticket_id, cand.locks)
            assert res.acquired is True
            for req in cand.locks:
                assert req.scope_key not in seen_scopes
                seen_scopes.add(req.scope_key)

        # Verify every deferred ticket conflicts cleanly against a held lock
        for cand in deferred:
            res = await locks.acquire(1, cand.ticket_id, cand.locks)
            assert res.acquired is False and len(res.conflicting_ticket_ids) >= 1

        # Wave-bisect merges all 81 clean tickets in selected wave and isolates exactly 3 culprit tickets
        culprits = {7, 33, 72}

        from collections.abc import Sequence

        class _SimDriver:
            async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
                _ = wave_branch
                return culprits.isdisjoint(ticket_ids)

        wave_ids = [cand.ticket_id for cand in selected]
        coordinator = WaveBisectCoordinator(_SimDriver())
        wave_result = await coordinator.merge_wave(wave_prefix="factory/wave-sim", ticket_ids=wave_ids)
        assert set(wave_result.culprit_ticket_ids) == culprits
        assert set(wave_result.merged_ticket_ids) == set(wave_ids) - culprits
        assert len(wave_result.merged_ticket_ids) == 81

        # Release locks for all selected tickets
        for cand in selected:
            assert await locks.release(1, cand.ticket_id) == 1

        # Feed outcomes into readiness metrics, circuit breaker, and ramp gate
        breaker = WaveCircuitBreaker(window_size=20, min_events=10, failure_rate_threshold=0.5)
        samples: list[TicketMetricSample] = []
        merged_set = set(wave_result.merged_ticket_ids)
        for tid in range(1, 101):
            is_merged = tid in merged_set
            breaker.record_outcome(is_merged)
            samples.append(
                TicketMetricSample(
                    ticket_id=tid,
                    merged=is_merged,
                    missed_conflict=False,
                    reverted=False,
                    holdout_passed=is_merged,
                    wave_latency_seconds=45.0 if is_merged else None,
                    total_tokens=1500,
                    compute_seconds=20.0,
                )
            )
        metrics = compute_readiness_metrics(samples)
        assert metrics.total_tickets == 100 and metrics.merged_tickets == 81
        assert metrics.merge_success_rate == 0.81
        assert metrics.missed_conflict_rate == 0.0

        # Trailing 16 deferred tickets trip the rolling 20-event circuit breaker -> rollback (25 -> 5)
        assert breaker.state == "open"
        tripped = evaluate_ramp_gate(
            samples,
            current_concurrency=25,
            circuit_breaker_open=not breaker.allow_dispatch(),
        )
        assert tripped.action == "rollback" and tripped.recommended_concurrency == 5
        assert "circuit_breaker_open" in tripped.reasons

        # With breaker closed, severe holdout_failure_rate (19/100 > 2x 5% cap) rolls back concurrency (25 -> 5)
        holdout_rb = evaluate_ramp_gate(samples, current_concurrency=25, circuit_breaker_open=False)
        assert holdout_rb.action == "rollback" and holdout_rb.recommended_concurrency == 5
        assert any("holdout_failure_rate" in r for r in holdout_rb.reasons)

        # Clean holdout cohort with 81% merge rate promotes 25 -> 100
        clean_holdout_samples = [
            TicketMetricSample(
                ticket_id=s.ticket_id,
                merged=s.merged,
                holdout_passed=True,
                wave_latency_seconds=s.wave_latency_seconds,
                total_tokens=s.total_tokens,
                compute_seconds=s.compute_seconds,
            )
            for s in samples
        ]
        promo = evaluate_ramp_gate(clean_holdout_samples, current_concurrency=25)
        assert promo.action == "promote" and promo.recommended_concurrency == 100

    asyncio.run(_run())
