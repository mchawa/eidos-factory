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

- SQLModel models: [`src/eidos_factory/db/models.py`](https://github.com/mchawa/eidos-factory/blob/main/src/eidos_factory/db/models.py)
- Initial schema migration (`001`): [`001_initial_schema.sql`](https://github.com/mchawa/eidos-factory/blob/main/src/eidos_factory/db/migrations/001_initial_schema.sql)
- Phase 4 approval index & metric columns (`002`): [`002_approval_index_and_metrics.sql`](https://github.com/mchawa/eidos-factory/blob/main/src/eidos_factory/db/migrations/002_approval_index_and_metrics.sql)

## Entity Summary

| Table | Purpose | Notable Constraints & Indexes |
| :--- | :--- | :--- |
| `repos` | Registered forge repositories (`github`, `gitlab`, `bare_git`). Retains `repo_id` scoping for future multi-repo expansion. | `UNIQUE (slug)` |
| `spec_allocations` | Atomic sequence allocator preventing `DLT-YYYY-NNN` / `EXP-YYYY-NNN` collisions across parallel sandboxes. | `PRIMARY KEY (repo_id, prefix, year)` |
| `tickets` | Operational work-queue state, PR/branch links, approved contract hash, and Phase 4 readiness metric columns (`gate_passed_at`, `merged_at`, `missed_conflict`, `reverted`). | `UNIQUE (repo_id, external_forge, external_issue_id)`; partial unique index `uq_tickets_awaiting_approval_pr` on `(repo_id, pr_number) WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL` |
| `delta_locks` | Cross-PR conflict ledger covering open unmerged `DLT-*` PRs and Direct Mode path scopes (`entity_direct`, `entity_blast_radius`, `file_path`). | `PRIMARY KEY (repo_id, ticket_id, scope_kind, scope_key)`; partial index `idx_delta_locks_active` for `lock_state IN ('declared', 'held')` |
| `worker_runs` | Sandboxed harness execution receipts (`stage`, `provider`, `model`, `harness`, token counts, `patch_sha256`, `artifact_uri`). | `CHECK (stage IN ('triage', 'explore', 'plan', 'build', 'verify', 'review'))` |
| `wave_batches` | Batched wave merge coordination records (`wave_branch`, `state`, `ticket_ids[]`, `merged_at`). | `CHECK (state IN ('assembling', 'testing', 'bisecting', 'merged', 'aborted'))` |
| `audit_events` | Append-only operational audit log with `JSONB` payload. | `ticket_id ON DELETE SET NULL` |

## Emitting Full DDL Offline

To inspect the exact SQL produced by Alembic without connecting to PostgreSQL:

```bash
uv run eidos-factory db-upgrade --sql
```

See [Deploy on Kubernetes](../how-to/deploy-kubernetes.md) for applying migrations and stamping pre-Alembic databases.
