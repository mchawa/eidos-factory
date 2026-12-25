---
type: tech/component
id: CMP-WORKFLOW-WORKER
title: "Temporal Worker Daemon & Activities"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "src/eidos_factory/workflows/worker.py"
domain: DOM-ORCHESTRATION
---
# Component: Temporal Worker Daemon & Activities

## Responsibility
Wraps `SpecIdAllocator`, `LockManager`, and pluggable `StageExecutor` implementations as Temporal `@activity.defn` methods, building one control-plane worker on `base_queue` plus one per-provider worker capped by `max_concurrent_runs`.

## Public Surface
- `StageExecutor`
- `FactoryActivities`
- `build_workers`
- `run_workers`
