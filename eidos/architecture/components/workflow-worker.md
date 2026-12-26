---
type: tech/component
id: CMP-WORKFLOW-WORKER
title: "Temporal Worker Daemon & Activities"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "apps/worker/src/eidos_factory/workflows/worker.py"
domain: DOM-ORCHESTRATION
---
# Component: Temporal Worker Daemon & Activities

## Responsibility
Wraps `SpecIdAllocator`, `LockManager` (mapping all 18 Eidos entity prefixes and `blast:` read-guard scopes cleanly), and pluggable `StageExecutor` implementations (including `publish_commit_statuses`) as Temporal `@activity.defn` methods with background activity heartbeating, building one control-plane worker on `base_queue` plus one per-provider worker capped by `max_concurrent_runs`, and draining workers cleanly via `SIGTERM`/`SIGINT` handlers or `stop_event` in `run_workers`.

## Public Surface
- `StageExecutor`
- `FactoryActivities`
- `build_workers`
- `run_workers`
