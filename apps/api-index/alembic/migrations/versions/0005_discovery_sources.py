"""Add discovery_sources table and nullable repos.discovery_source_id FK.

Revision ID: 0005
Revises: 0004
Create Date: 2027-01-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "discovery_sources",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("forge", sa.Text(), nullable=False),
        sa.Column("org_or_group", sa.Text(), nullable=False),
        sa.Column("api_base_url", sa.Text(), nullable=True),
        sa.Column("token_env", sa.Text(), nullable=True),
        sa.Column("webhook_secret_env", sa.Text(), nullable=True),
        sa.Column("require_eidos_dir", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "topic_filter",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("include_regex", sa.Text(), nullable=True),
        sa.Column("exclude_regex", sa.Text(), nullable=True),
        sa.Column("default_index_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("auto_provision_webhook", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("sync_interval_seconds", sa.Integer(), server_default=sa.text("3600"), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_discovered_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_registered_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_disabled_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("sync_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sync_failure_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("forge IN ('github', 'gitlab')", name="discovery_sources_forge_check"),
        sa.CheckConstraint(
            "sync_interval_seconds = 0 OR (sync_interval_seconds >= 60 AND sync_interval_seconds <= 86400)",
            name="discovery_sources_sync_interval_check",
        ),
        sa.CheckConstraint(
            "last_discovered_count >= 0 AND last_registered_count >= 0 AND last_disabled_count >= 0 "
            "AND sync_failure_count >= 0",
            name="discovery_sources_counts_check",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("forge", "org_or_group", name="discovery_sources_forge_org_key"),
    )
    op.create_index("idx_discovery_sources_next_sync", "discovery_sources", ["enabled", "next_sync_at"], unique=False)
    op.add_column("repos", sa.Column("discovery_source_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "repos_discovery_source_id_fkey",
        "repos",
        "discovery_sources",
        ["discovery_source_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("idx_repos_discovery_source_id", "repos", ["discovery_source_id"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_repos_discovery_source_id", table_name="repos")
    op.drop_constraint("repos_discovery_source_id_fkey", "repos", type_="foreignkey")
    op.drop_column("repos", "discovery_source_id")
    op.drop_index("idx_discovery_sources_next_sync", table_name="discovery_sources")
    op.drop_table("discovery_sources")
