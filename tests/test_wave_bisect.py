"""Tests for single-repo wave-bisect merge coordination."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest

from eidos_factory.scheduler import WaveBisectCoordinator


class _FakeWaveDriver:
    def __init__(self, failing_tickets: set[int]) -> None:
        self.failing_tickets = failing_tickets
        self.calls: list[tuple[str, tuple[int, ...]]] = []

    async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
        batch = tuple(ticket_ids)
        self.calls.append((wave_branch, batch))
        return not any(t in self.failing_tickets for t in batch)


def test_wave_bisect_merges_clean_and_isolates_culprits() -> None:
    """Verify INV-WAVE-BISECT-ISOLATES-CULPRITS: clean batches merge in 1 call; failing batches bisect cleanly."""

    async def _run() -> None:
        # 1. Clean wave succeeds in a single CI pass.
        clean_driver = _FakeWaveDriver(set())
        clean_res = await WaveBisectCoordinator(clean_driver).merge_wave(
            wave_prefix="factory/wave-1",
            ticket_ids=[1, 2, 3, 4],
        )
        assert clean_res.merged_ticket_ids == (1, 2, 3, 4)
        assert clean_res.culprit_ticket_ids == ()
        assert clean_res.wave_calls == 1

        # 2. Single culprit inside 8 tickets merges all 7 healthy tickets and isolates ticket 6.
        one_bad_driver = _FakeWaveDriver({6})
        one_bad = await WaveBisectCoordinator(one_bad_driver).merge_wave(
            wave_prefix="factory/wave-2",
            ticket_ids=[1, 2, 3, 4, 5, 6, 7, 8],
        )
        assert one_bad.merged_ticket_ids == (1, 2, 3, 4, 5, 7, 8)
        assert one_bad.culprit_ticket_ids == (6,)
        assert one_bad.wave_calls == 7
        assert all(b.startswith("factory/wave-2-") for b in one_bad.attempted_branches)

        # 3. Multiple culprits isolated without losing healthy siblings.
        two_bad = await WaveBisectCoordinator(_FakeWaveDriver({2, 5})).merge_wave(
            wave_prefix="factory/wave-3",
            ticket_ids=[1, 2, 3, 4, 5, 6],
        )
        assert two_bad.merged_ticket_ids == (1, 3, 4, 6)
        assert two_bad.culprit_ticket_ids == (2, 5)

        # 4. Invalid inputs rejected.
        coord = WaveBisectCoordinator(clean_driver)
        for bad_prefix in ("  ", "/// ", "-lead", "a..b", "bad ref"):
            with pytest.raises(ValueError, match="Invalid Git wave branch prefix"):
                await coord.merge_wave(wave_prefix=bad_prefix, ticket_ids=[1])
        with pytest.raises(ValueError, match="non-empty"):
            await coord.merge_wave(wave_prefix="factory/w", ticket_ids=[])
        with pytest.raises(ValueError, match="Invalid ticket_id"):
            await coord.merge_wave(wave_prefix="factory/w", ticket_ids=[True])
        with pytest.raises(ValueError, match="duplicates"):
            await coord.merge_wave(wave_prefix="factory/w", ticket_ids=[1, 1])

        # 5. Mid-wave exception preserves partial merged progress.
        from eidos_factory.scheduler import WaveMergeError

        class _FlakyDriver:
            def __init__(self) -> None:
                self.count = 0

            async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
                self.count += 1
                if self.count == 1:
                    return False
                if self.count == 2:
                    return True
                raise RuntimeError("CI runner exploded")

        with pytest.raises(WaveMergeError) as exc_info:
            await WaveBisectCoordinator(_FlakyDriver()).merge_wave(wave_prefix="factory/w", ticket_ids=[1, 2, 3, 4])
        assert exc_info.value.partial_result.merged_ticket_ids == (1, 2)

        # 6. max_wave_calls budget aborts runaway bisection while preserving partial merged progress.
        with pytest.raises(WaveMergeError, match="max_wave_calls") as budget_exc:
            await WaveBisectCoordinator(_FakeWaveDriver({6})).merge_wave(
                wave_prefix="factory/wave-budget",
                ticket_ids=[1, 2, 3, 4, 5, 6, 7, 8],
                max_wave_calls=3,
            )
        assert budget_exc.value.partial_result.wave_calls == 3
        assert budget_exc.value.partial_result.merged_ticket_ids == (1, 2, 3, 4)

        # 7. check_baseline detects broken main branch after full-wave failure without falsely blaming all tickets.
        class _BrokenMainDriver:
            async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
                _ = (wave_branch, ticket_ids)
                return False

        with pytest.raises(WaveMergeError, match="Baseline main branch CI is failing") as base_exc:
            await WaveBisectCoordinator(_BrokenMainDriver()).merge_wave(
                wave_prefix="factory/wave-base",
                ticket_ids=[1, 2, 3, 4],
                check_baseline=True,
            )
        assert base_exc.value.partial_result.culprit_ticket_ids == ()
        assert base_exc.value.partial_result.attempted_branches == ("factory/wave-base-1", "factory/wave-base-baseline")

        # Healthy baseline + 1 culprit proceeds cleanly with bisection.
        healthy_base_driver = _FakeWaveDriver({2})
        hb_res = await WaveBisectCoordinator(healthy_base_driver).merge_wave(
            wave_prefix="factory/wave-okbase",
            ticket_ids=[1, 2],
            check_baseline=True,
        )
        assert hb_res.merged_ticket_ids == (1,) and hb_res.culprit_ticket_ids == (2,)
        assert "factory/wave-okbase-baseline" in hb_res.attempted_branches

        # Single-ticket wave with check_baseline=True: broken main aborts without false culprit; healthy main isolates culprit; green short-circuits.
        with pytest.raises(WaveMergeError, match="Baseline main branch CI is failing") as single_base_exc:
            await WaveBisectCoordinator(_BrokenMainDriver()).merge_wave(
                wave_prefix="factory/wave-single-base",
                ticket_ids=[42],
                check_baseline=True,
            )
        assert single_base_exc.value.partial_result.culprit_ticket_ids == ()
        assert single_base_exc.value.partial_result.attempted_branches == (
            "factory/wave-single-base-1",
            "factory/wave-single-base-baseline",
        )

        single_culprit_res = await WaveBisectCoordinator(_FakeWaveDriver({42})).merge_wave(
            wave_prefix="factory/wave-single-culprit",
            ticket_ids=[42],
            check_baseline=True,
        )
        assert single_culprit_res.merged_ticket_ids == ()
        assert single_culprit_res.culprit_ticket_ids == (42,)
        assert single_culprit_res.attempted_branches == (
            "factory/wave-single-culprit-1",
            "factory/wave-single-culprit-baseline",
        )

        single_green_res = await WaveBisectCoordinator(_FakeWaveDriver(set())).merge_wave(
            wave_prefix="factory/wave-single-green",
            ticket_ids=[42],
            check_baseline=True,
        )
        assert single_green_res.merged_ticket_ids == (42,)
        assert single_green_res.wave_calls == 1

        with pytest.raises(ValueError, match="max_wave_calls"):
            await coord.merge_wave(wave_prefix="factory/w", ticket_ids=[1], max_wave_calls=0)

    asyncio.run(_run())
