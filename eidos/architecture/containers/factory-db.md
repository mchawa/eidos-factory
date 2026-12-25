---
type: tech/container
id: CNT-FACTORY-DB
title: "PostgreSQL Operational State & Migrations"
status: active
container_type: database
runtime: "PostgreSQL / SQL DDL"
source_path: "src/eidos_factory/db"
domain: DOM-ORCHESTRATION
tier: persistence

contracts:
  provides: []
  consumes: []
---
# Container: PostgreSQL Operational State & Migrations

## Architectural Boundary
Persistence tier storing mutable operational work-queue state (`tickets`), atomic `DLT-*` / `EXP-*` sequence allocators (`spec_allocations`), cross-PR blast-radius locks (`delta_locks`), execution receipts (`worker_runs`), wave batches (`wave_batches`), and audit logs (`audit_events`). Never stores Git living specifications.
