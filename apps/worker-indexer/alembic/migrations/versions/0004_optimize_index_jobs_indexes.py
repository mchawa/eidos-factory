"""Optimize index_jobs indexes: partial claim index and snapshot_id FK index.

Revision ID: 0004
Revises: 0003
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("idx_index_jobs_claim", table_name="index_jobs")
    op.create_index(
        "idx_index_jobs_claim",
        "index_jobs",
        ["status", "run_after", "priority", "id"],
        unique=False,
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "idx_index_jobs_snapshot_id",
        "index_jobs",
        ["snapshot_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_index_jobs_snapshot_id", table_name="index_jobs")
    op.drop_index("idx_index_jobs_claim", table_name="index_jobs")
    op.create_index(
        "idx_index_jobs_claim",
        "index_jobs",
        ["status", "run_after", "priority", "id"],
        unique=False,
    )
