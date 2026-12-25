---
type: tech/component
id: CMP-SCHEDULER-WAVE-COORDINATOR
title: "Single-Repo Wave-Bisect Merge Coordinator"
container: CNT-FACTORY-SCHEDULER
status: active
source_path: "src/eidos_factory/scheduler/waves.py"
domain: DOM-ORCHESTRATION
---
# Component: Single-Repo Wave-Bisect Merge Coordinator

## Responsibility
Merges batches of mutually disjoint ready PRs in a single CI pass via `WaveMergeDriver` and recursively binary-bisects failing waves to merge healthy PRs while isolating failing culprit tickets (preserving partial merge outcomes via `WaveMergeError`).

## Public Surface
- `WaveMergeDriver`
- `WaveMergeError`
- `WaveMergeResult`
- `WaveBisectCoordinator`
