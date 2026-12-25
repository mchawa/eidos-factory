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

Migration `002_approval_index_and_metrics.sql` adds the idempotent partial unique index `uq_tickets_awaiting_approval_pr` on `tickets (repo_id, pr_number) WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL` plus readiness metric columns (`gate_passed_at`, `merged_at`, `missed_conflict`, `reverted`). `db/repository.py` retains deterministic `ORDER BY updated_at DESC, id DESC` tie-breaking as defense-in-depth for pre-`002` databases.
