"""Initial eidos-factory PostgreSQL schema.

Revision ID: 0001
Revises:
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from eidos_factory.db.migrate import load_sql_statements

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in load_sql_statements("001_initial_schema.sql"):
        op.execute(statement)


def downgrade() -> None:
    for table in (
        "audit_events",
        "wave_batches",
        "worker_runs",
        "delta_locks",
        "tickets",
        "spec_allocations",
        "repos",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table}")
