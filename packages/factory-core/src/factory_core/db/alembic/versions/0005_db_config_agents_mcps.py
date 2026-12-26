"""Add PostgreSQL-primary factory config, agents, HTTP MCPs, allocations, and runtime leases.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from factory_core.db.migrate import load_sql_statements

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in load_sql_statements("005_db_config_agents_mcps.sql"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("ALTER TABLE worker_runs DROP COLUMN IF EXISTS mcp_snapshot")
    op.execute("ALTER TABLE worker_runs DROP COLUMN IF EXISTS agent_version")
    op.execute("ALTER TABLE worker_runs DROP COLUMN IF EXISTS agent_profile_id")
    op.execute("DROP TABLE IF EXISTS runtime_leases")
    op.execute("DROP TABLE IF EXISTS allocation_rules")
    op.execute("DROP TABLE IF EXISTS agent_profile_mcps")
    op.execute("DROP TABLE IF EXISTS agent_profile_revisions")
    op.execute("DROP TABLE IF EXISTS agent_profiles")
    op.execute("DROP TABLE IF EXISTS mcp_servers")
    op.execute("DROP TABLE IF EXISTS harness_configs")
    op.execute("DROP TABLE IF EXISTS provider_configs")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS api_base_url")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS webhook_secret_env")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS token_env")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS clone_url")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS enabled")
    op.execute("DROP TABLE IF EXISTS factory_settings")
