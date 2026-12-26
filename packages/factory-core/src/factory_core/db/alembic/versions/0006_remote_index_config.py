"""Add Remote Index Only deployment mode, global remote index config, and per-repo index settings.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from factory_core.db.migrate import load_sql_statements

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in load_sql_statements("006_remote_index_config.sql"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS index_max_snapshots")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS index_history_depth")
    op.execute("ALTER TABLE repos DROP COLUMN IF EXISTS index_enabled")
    op.execute("ALTER TABLE factory_settings DROP COLUMN IF EXISTS remote_index_config")
    op.execute("ALTER TABLE factory_settings DROP COLUMN IF EXISTS deployment_mode")
