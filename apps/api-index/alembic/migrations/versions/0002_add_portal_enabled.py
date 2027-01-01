"""Add portal_enabled default on server_settings and nullable override on repos.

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
    op.add_column(
        "server_settings",
        sa.Column("portal_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "repos",
        sa.Column("portal_enabled", sa.Boolean(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("repos", "portal_enabled")
    op.drop_column("server_settings", "portal_enabled")
