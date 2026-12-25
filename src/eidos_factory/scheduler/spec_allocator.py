"""Centralized DLT/EXP sequence allocator avoiding branch-local ID collisions."""

from __future__ import annotations

from datetime import UTC, datetime

from eidos_factory.db.repository import FactoryStateStore, SpecPrefix


class SpecIdAllocator:
    """Allocates globally unique DLT-YYYY-NNN and EXP-YYYY-NNN IDs via FactoryStateStore."""

    def __init__(self, store: FactoryStateStore) -> None:
        self._store = store

    async def allocate(
        self,
        repo_id: int,
        prefix: SpecPrefix,
        *,
        year: int | None = None,
    ) -> str:
        """Allocate and format the next unique spec ID for a repository and year."""
        target_year = datetime.now(UTC).year if year is None else year
        if target_year < 2000 or target_year > 9999:
            raise ValueError(f"Invalid spec allocation year: {target_year}")
        seq = await self._store.allocate_spec_seq(repo_id, prefix, target_year)
        if seq < 1:
            raise ValueError(f"State store returned non-positive sequence number: {seq}")
        return f"{prefix}-{target_year}-{seq:03d}"
