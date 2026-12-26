---
type: tech/container
id: CNT-FACTORY-SCHEDULER
title: "Single-Repo Lock & ID Allocation Scheduler"
status: active
container_type: library
runtime: "Python 3.14"
source_path: "packages/factory-core/src/eidos_factory/scheduler"
domain: DOM-ORCHESTRATION
tier: core

contracts:
  provides: []
  consumes: []
---
# Container: Single-Repo Lock & ID Allocation Scheduler

## Architectural Boundary
Core scheduling layer coordinating single-repo blast-radius conflict locking (`delta_locks`), greedy disjoint wave selection (`wave_batches`), and centralized atomic `DLT-YYYY-NNN` / `EXP-YYYY-NNN` sequence allocation across isolated worker sandboxes. Preserves `repo_id` scoping for future multi-repo expansion.

## Public Surface
- `LockManager`
- `SpecIdAllocator`
- `WaveBisectCoordinator`
- `WaveCandidate`
- `WaveMergeDriver`
- `WaveMergeError`
- `WaveMergeResult`
- `build_lock_requests`
- `locks_set_conflicts`
