"""Centralized DLT/EXP sequence allocator avoiding branch-local ID collisions."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from eidos_factory.db.repository import FactoryStateStore, SpecPrefix

_SPEC_FILENAME_RE = re.compile(r"\A(dlt|exp)-([0-9]{4})-([0-9]{1,9})(?:-[A-Za-z0-9._-]+)?\.md\Z", re.IGNORECASE)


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
        if (
            isinstance(target_year, bool)
            or not isinstance(target_year, int)
            or target_year < 2000
            or target_year > 9999
        ):
            raise ValueError(f"Invalid spec allocation year: {target_year}")
        seq = await self._store.allocate_spec_seq(repo_id, prefix, target_year)
        if seq < 1:
            raise ValueError(f"State store returned non-positive sequence number: {seq}")
        return f"{prefix}-{target_year}-{seq:03d}"

    async def seed_from_existing_specs(
        self,
        repo_id: int,
        eidos_dir: str | Path,
    ) -> dict[tuple[SpecPrefix, int], int]:
        """Scan eidos/deltas and eidos/explorations (including archive/) and advance sequences past brownfield IDs."""
        root = Path(eidos_dir)
        if root.is_symlink() or not root.is_dir():
            return {}
        root_resolved = root.resolve()
        max_by_key: dict[tuple[SpecPrefix, int], int] = {}
        for subdir, expected_prefix in (("deltas", "DLT"), ("explorations", "EXP")):
            folder = root / subdir
            if folder.is_symlink() or not folder.is_dir():
                continue
            folder_resolved = folder.resolve()
            if not folder_resolved.is_relative_to(root_resolved):
                continue
            for md_file in folder.rglob("*.md"):
                if md_file.is_symlink() or not md_file.is_file():
                    continue
                rel_parents = md_file.relative_to(folder).parents
                if any((folder / parent).is_symlink() for parent in rel_parents if parent != Path(".")):
                    continue
                if not md_file.resolve().is_relative_to(folder_resolved):
                    continue
                match = _SPEC_FILENAME_RE.fullmatch(md_file.name)
                if not match:
                    continue
                raw_prefix = match.group(1).upper()
                if raw_prefix != expected_prefix:
                    continue
                year = int(match.group(2))
                seq = int(match.group(3))
                if year < 2000 or year > 9999 or seq < 1:
                    continue
                key = (cast(SpecPrefix, raw_prefix), year)
                if seq > max_by_key.get(key, 0):
                    max_by_key[key] = seq

        seeded: dict[tuple[SpecPrefix, int], int] = {}
        for (prefix, year), max_seq in sorted(max_by_key.items()):
            seeded[(prefix, year)] = await self._store.advance_spec_seq(repo_id, prefix, year, max_seq)
        return seeded
