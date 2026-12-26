# Data Model (PostgreSQL)

## Why Tickets Are Not `SpecDelta`s or `Exploration`s

| Concept | Owner | Mutability | Cardinality |
| :--- | :--- | :--- | :--- |
| **Ticket** | PostgreSQL *(optionally mirrored from GitHub/GitLab Issues)* | High-churn (leases, retries, queue state, PR URL, actor approvals) | 1 per requested unit of work |
| **Exploration (`EXP-*`)** | Git (`eidos/explorations/`) | Branch-isolated spike (`INV-SPIKE-ISOLATION`); outcome `adopted` / `discarded` / `pivoted` | 0..N per ticket; `adopted` can fan out to multiple `DLT-*` tickets |
| **SpecDelta (`DLT-*`)** | Git (`eidos/deltas/`) | Commit-backed mutation contract (`intent`, `mutations`, `expect`, `tombstone`, `decisions`, `vcs`) | 1 per Planned Mode PR (0 for Direct Mode) |

External issue links (`external_forge`, `external_issue_id`, `pr_number`) live in PostgreSQL rather than inside `DLT-*` frontmatter so `eidos-ai` v1 schemas stay untouched.

## Authoritative Sources

The schema is versioned with **Alembic** over **`postgresql+psycopg://` (Psycopg v3)** and mirrored by **SQLModel** definitions:

- SQLModel models: [`packages/factory-core/src/factory_core/db/models.py`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/db/models.py)
- Initial schema migration (`0001`): [`001_initial_schema.sql`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/db/migrations/001_initial_schema.sql)
- Phase 4 approval index & metric columns (`0002`): [`002_approval_index_and_metrics.sql`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/db/migrations/002_approval_index_and_metrics.sql)
- Staged artifacts, `draft_head_sha`, & concurrency indexes (`0003`): [`003_staged_artifacts_and_indexes.sql`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/db/migrations/003_staged_artifacts_and_indexes.sql)
- Shared circuit-breaker persistence (`0004`): [`004_circuit_breaker_state.sql`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/db/migrations/004_circuit_breaker_state.sql)
- PostgreSQL-primary config, agents, MCPs, & leases (`0005`): [`005_db_config_agents_mcps.sql`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/db/migrations/005_db_config_agents_mcps.sql)
- Remote Index Only mode & per-repo snapshot settings (`0006`): [`006_remote_index_config.sql`](https://github.com/mchawa/eidos-factory/blob/main/packages/factory-core/src/factory_core/db/migrations/006_remote_index_config.sql)

## Entity Summary

| Table | Purpose | Notable Constraints & Indexes |
| :--- | :--- | :--- |
| `factory_settings` | Singleton runtime settings (`setup_completed`, `deployment_mode` `'full' \| 'index_only'`, `remote_index_config` JSONB, `protected_paths`, `spec_approval`, `merge_policy`, `allowed_egress_hosts`, `holdout`). | `CHECK (deployment_mode IN ('full', 'index_only'))` |
| `repos` | Registered forge repositories (`github`, `gitlab`, `bare_git`) with per-repo remote index overrides (`index_enabled`, `index_history_depth`, `index_max_snapshots`). | `UNIQUE (slug)` |
| `spec_allocations` | Atomic sequence allocator preventing `DLT-YYYY-NNN` / `EXP-YYYY-NNN` collisions across parallel sandboxes (`allocate_spec_seq` & monotonic `advance_spec_seq`). | `PRIMARY KEY (repo_id, prefix, year)` |
| `tickets` | Operational work-queue state, PR/branch links, pinned `draft_head_sha`, approved contract hash, and Phase 4 readiness metric columns (`gate_passed_at`, `merged_at`, `missed_conflict`, `reverted`). | `UNIQUE (repo_id, external_forge, external_issue_id)`; partial unique index `uq_tickets_awaiting_approval_pr`; `idx_tickets_repo_state`, `idx_tickets_parent_ticket_id`, & `idx_tickets_repo_pr` |
| `delta_locks` | Cross-PR conflict ledger covering open unmerged `DLT-*` PRs and Direct Mode path scopes (`entity_direct`, `entity_blast_radius`, `file_path`). | `PRIMARY KEY (repo_id, ticket_id, scope_kind, scope_key)`; partial index `idx_delta_locks_active` for `lock_state IN ('declared', 'held')` |
| `worker_runs` | Sandboxed harness execution receipts (`stage`, `provider`, `model`, `harness`, token counts, `patch_sha256`, `artifact_uri`). | `CHECK (stage IN ('triage', 'explore', 'plan', 'build', 'verify', 'review'))`; `idx_worker_runs_ticket_id` |
| `wave_batches` | Batched wave merge coordination records (`wave_branch`, `state`, `ticket_ids[]`, `merged_at`). | `CHECK (state IN ('assembling', 'testing', 'bisecting', 'merged', 'aborted'))` |
| `staged_artifacts` | Immutable SHA-256 keyed verified patch payloads and independent review verdicts shared across multi-pod worker replicas (`PostgresPatchArtifactStore`). | `PRIMARY KEY (patch_sha256)`; `idx_staged_artifacts_repo_ticket` on `(repo_id, ticket_id)` |
| `circuit_breaker_state` | Shared wave circuit-breaker state (`closed`, `open`, `half_open`, `manual_override`, `failure_rate`, `reason`, `updated_by`) enforcing dispatch gating across `console-api`, `intake`, and `worker`, paired with `pg_notify('eidos_factory_events', ...)` fan-out. | `PRIMARY KEY (breaker_key)`; `CHECK (state IN ('closed', 'open', 'half_open'))` |
| `audit_events` | Append-only operational audit log with `JSONB` payload. | `ticket_id ON DELETE SET NULL`; `idx_audit_events_ticket_id` |

## Emitting Full DDL Offline

To inspect the exact SQL produced by Alembic without connecting to PostgreSQL:

```bash
uv run eidos-factory db-upgrade --sql
```

See [Deploy on Kubernetes](../how-to/deploy-kubernetes.md) for applying migrations and stamping pre-Alembic databases.
