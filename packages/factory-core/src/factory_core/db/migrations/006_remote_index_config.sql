-- Eidos Factory Schema Migration 006: Remote Index Only Mode & Per-Repo Snapshot Settings
-- Adds deployment_mode and remote_index_config JSONB on factory_settings, plus per-repo
-- index_enabled, index_history_depth, and index_max_snapshots overrides on repos.

ALTER TABLE factory_settings
    ADD COLUMN IF NOT EXISTS deployment_mode TEXT NOT NULL DEFAULT 'full'
        CHECK (deployment_mode IN ('full', 'index_only')),
    ADD COLUMN IF NOT EXISTS remote_index_config JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE repos
    ADD COLUMN IF NOT EXISTS index_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS index_history_depth INT
        CHECK (index_history_depth IS NULL OR (index_history_depth >= 1 AND index_history_depth <= 100000)),
    ADD COLUMN IF NOT EXISTS index_max_snapshots INT
        CHECK (index_max_snapshots IS NULL OR (index_max_snapshots >= 1 AND index_max_snapshots <= 100));
