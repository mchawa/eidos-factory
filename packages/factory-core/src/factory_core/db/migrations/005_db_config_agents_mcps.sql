-- Eidos Factory Schema Migration 005: PostgreSQL-Primary Config, Agents, HTTP MCPs, Allocations & Leases
-- Replaces factory.yaml, workers/, and runners/ with PostgreSQL 18 as the single source of truth.

CREATE TABLE factory_settings (
    id                    INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    factory_name          TEXT NOT NULL DEFAULT 'eidos-factory',
    setup_completed       BOOLEAN NOT NULL DEFAULT FALSE,
    base_ref              TEXT NOT NULL DEFAULT 'origin/main',
    strict_drift          BOOLEAN NOT NULL DEFAULT TRUE,
    fail_on_warnings      BOOLEAN NOT NULL DEFAULT TRUE,
    spec_approval         JSONB NOT NULL DEFAULT '{}'::jsonb,
    protected_paths       TEXT[] NOT NULL DEFAULT '{}',
    merge_policy          JSONB NOT NULL DEFAULT '{}'::jsonb,
    temporal_address      TEXT NOT NULL DEFAULT 'localhost:7233',
    temporal_namespace    TEXT NOT NULL DEFAULT 'default',
    temporal_task_queue   TEXT NOT NULL DEFAULT 'eidos-factory',
    holdout               JSONB,
    allowed_egress_hosts  TEXT[] NOT NULL DEFAULT '{}',
    updated_by            TEXT,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE repos
    ADD COLUMN IF NOT EXISTS enabled BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS clone_url TEXT,
    ADD COLUMN IF NOT EXISTS token_env TEXT,
    ADD COLUMN IF NOT EXISTS webhook_secret_env TEXT,
    ADD COLUMN IF NOT EXISTS api_base_url TEXT;

CREATE TABLE provider_configs (
    name                 TEXT PRIMARY KEY,
    api_key_env          TEXT NOT NULL,
    max_concurrent_runs  INT NOT NULL DEFAULT 20
                         CHECK (max_concurrent_runs >= 1 AND max_concurrent_runs <= 5000),
    backoff_max_retries  INT NOT NULL DEFAULT 5
                         CHECK (backoff_max_retries >= 0 AND backoff_max_retries <= 20),
    enabled              BOOLEAN NOT NULL DEFAULT TRUE,
    updated_by           TEXT,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE harness_configs (
    name                     TEXT PRIMARY KEY CHECK (name IN ('goose', 'opencode')),
    image                    TEXT NOT NULL DEFAULT 'ghcr.io/mchawa/eidos-factory/worker:0.1',
    default_timeout_seconds  INT NOT NULL DEFAULT 1800
                             CHECK (default_timeout_seconds >= 30 AND default_timeout_seconds <= 86400),
    max_turns_per_stage      INT NOT NULL DEFAULT 40
                             CHECK (max_turns_per_stage >= 1 AND max_turns_per_stage <= 500),
    enabled                  BOOLEAN NOT NULL DEFAULT TRUE,
    updated_by               TEXT,
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE mcp_servers (
    id                  BIGSERIAL PRIMARY KEY,
    slug                TEXT NOT NULL UNIQUE,
    display_name        TEXT NOT NULL,
    transport           TEXT NOT NULL CHECK (transport IN ('streamable_http', 'sse')),
    url                 TEXT NOT NULL,
    allow_private_host  BOOLEAN NOT NULL DEFAULT FALSE,
    auth_header_name    TEXT,
    auth_token_env      TEXT,
    risk_level          TEXT NOT NULL DEFAULT 'read_only'
                        CHECK (risk_level IN ('read_only', 'mutating', 'external')),
    declared_tools      TEXT[] NOT NULL DEFAULT '{}',
    version             INT NOT NULL DEFAULT 1 CHECK (version >= 1),
    enabled             BOOLEAN NOT NULL DEFAULT TRUE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE agent_profiles (
    id                   BIGSERIAL PRIMARY KEY,
    slug                 TEXT NOT NULL UNIQUE,
    display_name         TEXT NOT NULL,
    role                 TEXT NOT NULL
                         CHECK (role IN ('triage', 'researcher', 'planner', 'builder', 'reviewer')),
    harness_name         TEXT NOT NULL REFERENCES harness_configs(name),
    provider_name        TEXT REFERENCES provider_configs(name),
    model                TEXT,
    max_concurrent_runs  INT NOT NULL DEFAULT 10
                         CHECK (max_concurrent_runs >= 1 AND max_concurrent_runs <= 5000),
    prompt_body          TEXT NOT NULL,
    allowed_builtins     TEXT[] NOT NULL DEFAULT '{}',
    allowed_tool_kinds   TEXT[] NOT NULL DEFAULT '{}',
    version              INT NOT NULL DEFAULT 1 CHECK (version >= 1),
    enabled              BOOLEAN NOT NULL DEFAULT TRUE,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE agent_profile_revisions (
    id              BIGSERIAL PRIMARY KEY,
    entity_kind     TEXT NOT NULL CHECK (entity_kind IN ('agent_profile', 'mcp_server')),
    entity_id       BIGINT NOT NULL,
    version         INT NOT NULL CHECK (version >= 1),
    snapshot        JSONB NOT NULL,
    change_summary  TEXT NOT NULL DEFAULT '',
    changed_by      TEXT NOT NULL DEFAULT 'system',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (entity_kind, entity_id, version)
);

CREATE INDEX IF NOT EXISTS idx_agent_profile_revisions_entity
    ON agent_profile_revisions (entity_kind, entity_id, version);

CREATE TABLE agent_profile_mcps (
    agent_profile_id  BIGINT NOT NULL REFERENCES agent_profiles(id) ON DELETE CASCADE,
    mcp_server_id     BIGINT NOT NULL REFERENCES mcp_servers(id) ON DELETE RESTRICT,
    allowed_tools     TEXT[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (agent_profile_id, mcp_server_id)
);

CREATE TABLE allocation_rules (
    id                BIGSERIAL PRIMARY KEY,
    repo_id           BIGINT REFERENCES repos(id) ON DELETE CASCADE,
    mode              TEXT CHECK (mode IS NULL OR mode IN ('direct', 'planned', 'exploration')),
    stage             TEXT NOT NULL
                      CHECK (stage IN ('triage', 'research', 'plan', 'build', 'review')),
    domain_tag        TEXT,
    label_tag         TEXT,
    priority          INT NOT NULL DEFAULT 100,
    agent_profile_id  BIGINT NOT NULL REFERENCES agent_profiles(id) ON DELETE RESTRICT,
    enabled           BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_allocation_rules_stage_prio
    ON allocation_rules (stage, priority);

CREATE TABLE runtime_leases (
    lease_id          TEXT PRIMARY KEY,
    provider_name     TEXT NOT NULL,
    agent_profile_id  BIGINT REFERENCES agent_profiles(id) ON DELETE SET NULL,
    ticket_id         BIGINT REFERENCES tickets(id) ON DELETE SET NULL,
    worker_id         TEXT NOT NULL,
    acquired_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    heartbeat_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at        TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runtime_leases_expires_at
    ON runtime_leases (expires_at);

CREATE INDEX IF NOT EXISTS idx_runtime_leases_provider_agent
    ON runtime_leases (provider_name, agent_profile_id);

ALTER TABLE worker_runs
    ADD COLUMN IF NOT EXISTS agent_profile_id BIGINT REFERENCES agent_profiles(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS agent_version INT,
    ADD COLUMN IF NOT EXISTS mcp_snapshot JSONB;
