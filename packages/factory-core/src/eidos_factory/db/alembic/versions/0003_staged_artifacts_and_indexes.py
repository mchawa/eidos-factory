"""Add staged_artifacts table, tickets.draft_head_sha, and concurrency indexes.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from eidos_factory.db.migrate import load_sql_statements

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in load_sql_statements("003_staged_artifacts_and_indexes.sql"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_tickets_repo_pr")
    op.execute("DROP INDEX IF EXISTS idx_tickets_repo_state")
    op.execute("DROP INDEX IF EXISTS idx_tickets_parent_ticket_id")
    op.execute("DROP INDEX IF EXISTS idx_audit_events_ticket_id")
    op.execute("DROP INDEX IF EXISTS idx_worker_runs_ticket_id")
    op.execute("DROP INDEX IF EXISTS idx_staged_artifacts_repo_ticket")
    op.execute("DROP TABLE IF EXISTS staged_artifacts")
    op.execute("ALTER TABLE tickets DROP COLUMN IF EXISTS draft_head_sha")
