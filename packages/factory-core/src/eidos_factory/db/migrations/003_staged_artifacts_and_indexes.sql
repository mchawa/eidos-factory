-- Eidos Factory Schema Migration 003: Staged Patch Artifacts & Concurrency Indexes
-- Adds tickets.draft_head_sha, PostgreSQL-backed staged_artifacts table, and FK/query indexes for 1000+ concurrency.

ALTER TABLE tickets
    ADD COLUMN IF NOT EXISTS draft_head_sha TEXT;

CREATE TABLE staged_artifacts (
    patch_sha256    TEXT PRIMARY KEY,
    repo_id         BIGINT NOT NULL REFERENCES repos(id),
    ticket_id       BIGINT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    pr_number       INT,
    branch          TEXT NOT NULL,
    base_head_sha   TEXT NOT NULL,
    spec_id         TEXT,
    delta_path      TEXT,
    spec_verified   BOOLEAN NOT NULL DEFAULT FALSE,
    payload         JSONB NOT NULL,
    review_approved BOOLEAN,
    review_reason   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_staged_artifacts_repo_ticket
    ON staged_artifacts (repo_id, ticket_id);

CREATE INDEX IF NOT EXISTS idx_worker_runs_ticket_id
    ON worker_runs (ticket_id);

CREATE INDEX IF NOT EXISTS idx_audit_events_ticket_id
    ON audit_events (ticket_id);

CREATE INDEX IF NOT EXISTS idx_tickets_parent_ticket_id
    ON tickets (parent_ticket_id)
    WHERE parent_ticket_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_tickets_repo_state
    ON tickets (repo_id, state);

CREATE INDEX IF NOT EXISTS idx_tickets_repo_pr
    ON tickets (repo_id, pr_number)
    WHERE pr_number IS NOT NULL;
