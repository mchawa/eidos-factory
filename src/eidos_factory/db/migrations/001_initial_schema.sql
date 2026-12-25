-- Initial eidos-factory PostgreSQL schema (Phase 0 baseline)
-- Separates mutable operational work-queue state from Git-versioned Eidos specs.

CREATE TABLE repos (
    id                  BIGSERIAL PRIMARY KEY,
    slug                TEXT NOT NULL UNIQUE,
    forge               TEXT NOT NULL CHECK (forge IN ('github', 'gitlab', 'bare_git')),
    default_branch      TEXT NOT NULL DEFAULT 'main',
    internal_remote_url TEXT,
    indexed_main_sha    TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Atomic sequence allocator preventing DLT-YYYY-NNN collisions across parallel sandboxes
CREATE TABLE spec_allocations (
    repo_id    BIGINT NOT NULL REFERENCES repos(id),
    prefix     TEXT NOT NULL CHECK (prefix IN ('DLT', 'EXP')),
    year       INT NOT NULL,
    last_seq   INT NOT NULL DEFAULT 0,
    PRIMARY KEY (repo_id, prefix, year)
);

CREATE TABLE tickets (
    id                      BIGSERIAL PRIMARY KEY,
    repo_id                 BIGINT NOT NULL REFERENCES repos(id),
    parent_ticket_id        BIGINT REFERENCES tickets(id),
    external_forge          TEXT,
    external_issue_id       TEXT,
    title                   TEXT NOT NULL,
    body                    TEXT NOT NULL,
    mode                    TEXT NOT NULL CHECK (mode IN ('direct', 'planned', 'exploration')),
    state                   TEXT NOT NULL CHECK (state IN (
                                'queued', 'triaging', 'planning', 'awaiting_spec_approval',
                                'waiting_lock', 'building', 'verifying', 'reviewing',
                                'awaiting_merge', 'merging', 'merged', 'blocked', 'failed', 'cancelled'
                            )),
    branch_name             TEXT,
    pr_number               INT,
    exp_id                  TEXT,
    dlt_id                  TEXT,
    base_commit_sha         TEXT,
    approved_contract_hash  TEXT,
    approved_by             TEXT,
    approved_at             TIMESTAMPTZ,
    priority                INT NOT NULL DEFAULT 100,
    attempts                INT NOT NULL DEFAULT 0,
    max_attempts            INT NOT NULL DEFAULT 3,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (repo_id, external_forge, external_issue_id)
);

-- Cross-PR conflict ledger covering all open unmerged DLT-* PRs and Direct Mode path scopes
CREATE TABLE delta_locks (
    repo_id      BIGINT NOT NULL REFERENCES repos(id),
    ticket_id    BIGINT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    scope_kind   TEXT NOT NULL CHECK (scope_kind IN ('entity_direct', 'entity_blast_radius', 'file_path')),
    scope_key    TEXT NOT NULL,
    operation    TEXT NOT NULL CHECK (operation IN ('add', 'modify', 'remove', 'deprecate', 'read_guard')),
    lock_state   TEXT NOT NULL CHECK (lock_state IN ('declared', 'held', 'released')),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (repo_id, ticket_id, scope_kind, scope_key)
);

CREATE INDEX idx_delta_locks_active
    ON delta_locks (repo_id, scope_key, lock_state)
    WHERE lock_state IN ('declared', 'held');

CREATE TABLE worker_runs (
    id              BIGSERIAL PRIMARY KEY,
    ticket_id       BIGINT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    stage           TEXT NOT NULL CHECK (stage IN ('triage', 'explore', 'plan', 'build', 'verify', 'review')),
    provider        TEXT NOT NULL,
    model           TEXT NOT NULL,
    harness         TEXT NOT NULL,
    sandbox_name    TEXT,
    exit_code       INT,
    input_tokens    BIGINT,
    output_tokens   BIGINT,
    patch_sha256    TEXT,
    artifact_uri    TEXT,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);

CREATE TABLE wave_batches (
    id            BIGSERIAL PRIMARY KEY,
    repo_id       BIGINT NOT NULL REFERENCES repos(id),
    wave_branch   TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('assembling', 'testing', 'bisecting', 'merged', 'aborted')),
    ticket_ids    BIGINT[] NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    merged_at     TIMESTAMPTZ
);

CREATE TABLE audit_events (
    id          BIGSERIAL PRIMARY KEY,
    ticket_id   BIGINT REFERENCES tickets(id) ON DELETE SET NULL,
    actor       TEXT NOT NULL,
    event_type  TEXT NOT NULL,
    payload     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
