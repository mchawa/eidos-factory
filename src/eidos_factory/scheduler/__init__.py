"""Centralized DLT/EXP sequence allocation, conflict locks, and wave planning."""

from eidos_factory.scheduler.locks import (
    LockManager,
    WaveCandidate,
    build_lock_requests,
    locks_set_conflicts,
)
from eidos_factory.scheduler.spec_allocator import SpecIdAllocator
from eidos_factory.scheduler.waves import (
    WaveBisectCoordinator,
    WaveMergeDriver,
    WaveMergeError,
    WaveMergeResult,
)

__all__ = [
    "LockManager",
    "SpecIdAllocator",
    "WaveBisectCoordinator",
    "WaveCandidate",
    "WaveMergeDriver",
    "WaveMergeError",
    "WaveMergeResult",
    "build_lock_requests",
    "locks_set_conflicts",
]
