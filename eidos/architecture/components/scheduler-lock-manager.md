---
type: tech/component
id: CMP-SCHEDULER-LOCK-MANAGER
title: "Single-Repo Conflict Lock & Wave Scheduler"
container: CNT-FACTORY-SCHEDULER
status: active
source_path: "packages/factory-core/src/eidos_factory/scheduler/locks.py"
domain: DOM-ORCHESTRATION
---
# Component: Single-Repo Conflict Lock & Wave Scheduler

## Responsibility
Translates SpecDelta mutations, 1-hop blast-radius IDs, and Direct Mode paths (strictly validating canonical repo-relative paths and rejecting control characters, empty `//` segments, `.`, and `..`) into deduplicated `delta_locks` requests, coordinates atomic acquisition/release via `FactoryStateStore`, and greedily selects conflict-free priority-ordered execution waves using indexed write/read held-scope sets (`O(H + N*M)` conflict checks; `O(H + N log N + N*M)` including priority sorting).

## Public Surface
- `LockManager`
- `WaveCandidate`
- `build_lock_requests`
- `locks_set_conflicts`
