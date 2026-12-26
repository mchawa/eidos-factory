"""Single-repo blast-radius conflict lock manager and disjoint wave selector."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from eidos_factory.db.repository import (
    WRITE_LOCK_OPERATIONS,
    DeltaLockRecord,
    FactoryStateStore,
    LockAcquireResult,
    LockOperation,
    LockRequest,
    LockScopeKind,
    locks_conflict,
)

_VALID_MUTATION_OPS: frozenset[str] = frozenset(WRITE_LOCK_OPERATIONS)


@dataclass(frozen=True, slots=True)
class WaveCandidate:
    """Queued ticket awaiting dispatch inside a single-repo execution wave."""

    ticket_id: int
    priority: int
    created_order: int
    locks: tuple[LockRequest, ...]


def _normalize_file_path(raw_path: str) -> str:
    if "\x00" in raw_path or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_path):
        raise ValueError(f"Unsafe lock file path containing control character: '{raw_path}'")
    cleaned = raw_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned or cleaned.startswith("/") or cleaned.endswith("/"):
        raise ValueError(f"Unsafe or empty lock file path: '{raw_path}'")
    parts = cleaned.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Unsafe or non-canonical lock file path: '{raw_path}'")
    return cleaned


def build_lock_requests(
    *,
    mutations: Sequence[Mapping[str, Any]] = (),
    blast_radius_ids: Iterable[str] = (),
    file_paths: Iterable[str] = (),
) -> tuple[LockRequest, ...]:
    """Derive deduplicated LockRequest tuples from SpecDelta mutations, 1-hop blast radius, and paths."""
    deduped: dict[tuple[LockScopeKind, str], LockRequest] = {}
    for mutation in mutations:
        op = str(mutation.get("operation", "")).strip()
        target = str(mutation.get("target", "")).strip()
        if op not in _VALID_MUTATION_OPS:
            raise ValueError(f"Unsupported mutation operation for lock planning: '{op}'")
        if not target:
            raise ValueError("Mutation target must be non-empty for lock planning.")
        key: tuple[LockScopeKind, str] = ("entity_direct", target)
        deduped[key] = LockRequest(scope_kind="entity_direct", scope_key=target, operation=cast(LockOperation, op))

    for raw_id in blast_radius_ids:
        entity_id = raw_id.strip()
        if not entity_id:
            continue
        if ("entity_direct", entity_id) in deduped:
            continue
        key = ("entity_blast_radius", entity_id)
        deduped[key] = LockRequest(scope_kind="entity_blast_radius", scope_key=entity_id, operation="read_guard")

    for raw_path in file_paths:
        normalized = _normalize_file_path(raw_path)
        key = ("file_path", normalized)
        deduped[key] = LockRequest(scope_kind="file_path", scope_key=normalized, operation="modify")

    return tuple(deduped.values())


def locks_set_conflicts(
    left: Sequence[LockRequest | DeltaLockRecord],
    right: Sequence[LockRequest | DeltaLockRecord],
) -> bool:
    """Return True if any lock scope overlaps across two lock sets with at least one write operation."""
    right_by_key: dict[str, list[LockOperation]] = {}
    for entry in right:
        right_by_key.setdefault(entry.scope_key, []).append(entry.operation)

    for entry in left:
        other_ops = right_by_key.get(entry.scope_key)
        if not other_ops:
            continue
        if any(locks_conflict(entry.operation, other_op) for other_op in other_ops):
            return True
    return False


class LockManager:
    """Coordinates single-repo delta_locks acquisition, release, and wave selection."""

    def __init__(self, store: FactoryStateStore) -> None:
        self._store = store

    async def acquire(
        self,
        repo_id: int,
        ticket_id: int,
        locks: Sequence[LockRequest],
    ) -> LockAcquireResult:
        """Atomically acquire all requested locks for a ticket."""
        return await self._store.try_acquire_locks(repo_id, ticket_id, locks)

    async def release(self, repo_id: int, ticket_id: int) -> int:
        """Release all active locks owned by a ticket."""
        return await self._store.release_locks(repo_id, ticket_id)

    async def list_active(self, repo_id: int) -> list[DeltaLockRecord]:
        """List currently held or declared locks in a repository."""
        return await self._store.list_active_locks(repo_id)

    def select_ready_wave(
        self,
        candidates: Sequence[WaveCandidate],
        *,
        max_batch_size: int = 15,
        held_locks: Sequence[DeltaLockRecord] = (),
    ) -> list[WaveCandidate]:
        """Greedily pick up to max_batch_size mutually disjoint candidates (O(H + N*M) conflict checks; O(H + N log N + N*M) with sorting)."""
        if isinstance(max_batch_size, bool) or not isinstance(max_batch_size, int) or max_batch_size < 1:
            raise ValueError("max_batch_size must be >= 1.")
        held_writes: set[str] = set()
        held_reads: set[str] = set()
        for lock in held_locks:
            if lock.lock_state != "held":
                continue
            if lock.operation in WRITE_LOCK_OPERATIONS:
                held_writes.add(lock.scope_key)
            else:
                held_reads.add(lock.scope_key)

        selected: list[WaveCandidate] = []
        ordered = sorted(candidates, key=lambda c: (c.priority, c.created_order, c.ticket_id))
        for candidate in ordered:
            if len(selected) >= max_batch_size:
                break
            conflict = False
            for req in candidate.locks:
                if req.operation in WRITE_LOCK_OPERATIONS:
                    if req.scope_key in held_writes or req.scope_key in held_reads:
                        conflict = True
                        break
                elif req.scope_key in held_writes:
                    conflict = True
                    break
            if conflict:
                continue
            selected.append(candidate)
            for req in candidate.locks:
                if req.operation in WRITE_LOCK_OPERATIONS:
                    held_writes.add(req.scope_key)
                else:
                    held_reads.add(req.scope_key)
        return selected
