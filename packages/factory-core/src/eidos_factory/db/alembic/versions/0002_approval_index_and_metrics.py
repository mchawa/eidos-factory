"""Add awaiting-approval unique index and readiness metric columns.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from eidos_factory.db.migrate import load_sql_statements

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in load_sql_statements("002_approval_index_and_metrics.sql"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_tickets_awaiting_approval_pr")
    op.execute(
        "ALTER TABLE tickets "
        "DROP COLUMN IF EXISTS reverted, "
        "DROP COLUMN IF EXISTS missed_conflict, "
        "DROP COLUMN IF EXISTS merged_at, "
        "DROP COLUMN IF EXISTS gate_passed_at"
    )
