-- Phase 4 migration: enforce unique awaiting-approval PR/MR targets and add readiness metric columns.
-- Note: on pre-existing databases, resolve any duplicate (repo_id, pr_number) rows in
-- state = 'awaiting_spec_approval' before creating the unique index.

CREATE UNIQUE INDEX IF NOT EXISTS uq_tickets_awaiting_approval_pr
    ON tickets (repo_id, pr_number)
    WHERE state = 'awaiting_spec_approval' AND pr_number IS NOT NULL;

ALTER TABLE tickets
    ADD COLUMN IF NOT EXISTS gate_passed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS merged_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS missed_conflict BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS reverted BOOLEAN NOT NULL DEFAULT FALSE;
