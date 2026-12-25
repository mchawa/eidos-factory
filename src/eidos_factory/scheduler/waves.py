"""Single-repo batched wave-merge coordinator with binary bisection on CI failure."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

_INVALID_REF_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


class WaveMergeDriver(Protocol):
    """Adapter executing a wave branch merge and CI validation on the target repository."""

    async def try_merge_wave(self, wave_branch: str, ticket_ids: Sequence[int]) -> bool:
        """Attempt to merge ticket_ids onto wave_branch, run CI, and fast-forward main on green.

        When ``ticket_ids`` is empty (invoked by ``check_baseline=True``), implementations must run
        CI against unmodified ``main`` without merging any ticket branch.
        """
        ...


@dataclass(frozen=True, slots=True)
class WaveMergeResult:
    """Outcome of merging a disjoint ticket batch with automatic binary bisection."""

    merged_ticket_ids: tuple[int, ...]
    culprit_ticket_ids: tuple[int, ...]
    wave_calls: int
    attempted_branches: tuple[str, ...]


class WaveMergeError(RuntimeError):
    """Raised when a wave merge driver fails, preserving partial merged/culprit progress."""

    def __init__(self, message: str, *, partial_result: WaveMergeResult) -> None:
        super().__init__(message)
        self.partial_result = partial_result


def _validate_wave_prefix(raw_prefix: str) -> str:
    prefix = raw_prefix.strip().strip("/")
    if not prefix or prefix.startswith("-") or ".." in prefix or "//" in prefix or _INVALID_REF_RE.search(prefix):
        raise ValueError(f"Invalid Git wave branch prefix: '{raw_prefix}'")
    return prefix


class WaveBisectCoordinator:
    """Merges disjoint green PR batches in one CI pass, bisecting only failing waves."""

    def __init__(self, driver: WaveMergeDriver) -> None:
        self._driver = driver

    async def merge_wave(
        self,
        *,
        wave_prefix: str,
        ticket_ids: Sequence[int],
        max_wave_calls: int | None = None,
        check_baseline: bool = False,
    ) -> WaveMergeResult:
        """Merge ticket_ids via binary bisection with optional call budget and broken-main baseline guard."""
        prefix = _validate_wave_prefix(wave_prefix)
        if not ticket_ids:
            raise ValueError("ticket_ids must be non-empty.")
        for tid in ticket_ids:
            if isinstance(tid, bool) or not isinstance(tid, int) or tid < 1:
                raise ValueError(f"Invalid ticket_id in wave batch: {tid!r}")
        if len(set(ticket_ids)) != len(ticket_ids):
            raise ValueError("ticket_ids must not contain duplicates.")
        if max_wave_calls is not None and (
            isinstance(max_wave_calls, bool) or not isinstance(max_wave_calls, int) or max_wave_calls < 1
        ):
            raise ValueError("max_wave_calls must be a positive integer or None.")
        if not isinstance(check_baseline, bool):
            raise ValueError("check_baseline must be a boolean.")

        merged: list[int] = []
        culprits: list[int] = []
        attempted: list[str] = []
        counter = 0

        def _partial() -> WaveMergeResult:
            return WaveMergeResult(
                merged_ticket_ids=tuple(merged),
                culprit_ticket_ids=tuple(culprits),
                wave_calls=counter,
                attempted_branches=tuple(attempted),
            )

        async def _invoke_driver(branch: str, batch: tuple[int, ...]) -> bool:
            nonlocal counter
            if max_wave_calls is not None and counter >= max_wave_calls:
                raise WaveMergeError(
                    f"Wave bisection exceeded max_wave_calls budget ({max_wave_calls}).",
                    partial_result=_partial(),
                )
            counter += 1
            attempted.append(branch)
            try:
                return await self._driver.try_merge_wave(branch, batch)
            except Exception as exc:
                raise WaveMergeError(f"Wave driver failed on '{branch}': {exc}", partial_result=_partial()) from exc

        async def _attempt(batch: tuple[int, ...], *, is_root: bool = False) -> None:
            branch = f"{prefix}-{counter + 1}"
            ok = await _invoke_driver(branch, batch)
            if ok:
                merged.extend(batch)
                return
            if is_root and check_baseline:
                baseline_ok = await _invoke_driver(f"{prefix}-baseline", ())
                if not baseline_ok:
                    raise WaveMergeError(
                        "Baseline main branch CI is failing; aborting wave bisection to avoid false culprits.",
                        partial_result=_partial(),
                    )
            if len(batch) == 1:
                culprits.append(batch[0])
                return
            mid = len(batch) // 2
            await _attempt(batch[:mid])
            await _attempt(batch[mid:])

        await _attempt(tuple(ticket_ids), is_root=True)
        return _partial()
