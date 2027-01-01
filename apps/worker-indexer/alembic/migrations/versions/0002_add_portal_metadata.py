"""Add portal bundle metadata columns on snapshots.

Revision ID: 0002
Revises: 0001
Create Date: 2027-01-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("snapshots", sa.Column("portal_prefix", sa.Text(), nullable=True))
    op.add_column("snapshots", sa.Column("portal_built_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("snapshots", sa.Column("portal_warning", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("snapshots", "portal_warning")
    op.drop_column("snapshots", "portal_built_at")
    op.drop_column("snapshots", "portal_prefix")
