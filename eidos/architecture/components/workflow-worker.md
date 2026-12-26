---
type: tech/component
id: CMP-WORKFLOW-WORKER
title: "Temporal Worker Daemon & Activities"
container: CNT-FACTORY-WORKFLOWS
status: active
source_path: "apps/worker/src/worker/activities/worker.py"
domain: DOM-ORCHESTRATION
---
# Component: Temporal Worker Daemon & Activities

## Responsibility
Wraps `SpecIdAllocator`, `LockManager` (mapping all 18 Eidos entity prefixes and `blast:` read-guard scopes cleanly), wave merge selection/execution (`select_wave_candidates`, `execute_wave_merge` via `GitWaveMergeDriver` or dynamic multi-repo fallback and `WaveBisectCoordinator`), dynamic stage-agent resolution (`resolve_stage_agent`) and optional triage (`triage_ticket`), and pluggable `StageExecutor` implementations (including `publish_commit_statuses` and optional `ResolvedAgentSpec` snapshots) as Temporal `@activity.defn` methods with background activity heartbeating. Registers `SinglePRTicketWorkflow`, `DeltaArchiveWorkflow`, and `WaveMergeWorkflow` on the control-plane worker (`base_queue`) plus one per-provider worker capped by `max_concurrent_runs`, and drains workers cleanly via `SIGTERM`/`SIGINT` handlers or `stop_event` in `run_workers`.

## Public Surface
- `StageExecutor`
- `FactoryActivities`
- `build_workers`
- `run_workers`
