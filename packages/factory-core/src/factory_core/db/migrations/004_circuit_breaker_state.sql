-- Eidos Factory Schema Migration 004: Persistent Circuit Breaker State
-- Stores shared wave/dispatch circuit-breaker state across console-api, intake, and worker replicas.

CREATE TABLE circuit_breaker_state (
    breaker_key     TEXT PRIMARY KEY,
    state           TEXT NOT NULL DEFAULT 'closed'
                    CHECK (state IN ('closed', 'open', 'half_open')),
    manual_override BOOLEAN NOT NULL DEFAULT FALSE,
    failure_rate    DOUBLE PRECISION NOT NULL DEFAULT 0.0
                    CHECK (failure_rate >= 0.0 AND failure_rate <= 1.0),
    reason          TEXT,
    updated_by      TEXT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

