"""Add repos.tracked_branches JSONB configuration with default_branch backfill.

Revision ID: 0002
Revises: 0001
Create Date: 2027-01-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "repos",
        sa.Column(
            "tracked_branches",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.execute(
        sa.text(
            "UPDATE repos SET tracked_branches = jsonb_build_array(default_branch) "
            "WHERE jsonb_array_length(tracked_branches) = 0"
        )
    )


def downgrade() -> None:
    op.drop_column("repos", "tracked_branches")
