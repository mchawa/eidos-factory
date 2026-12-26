"""Add circuit_breaker_state table for shared multi-replica circuit breaker state.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from eidos_factory.db.migrate import load_sql_statements

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for statement in load_sql_statements("004_circuit_breaker_state.sql"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS circuit_breaker_state")
