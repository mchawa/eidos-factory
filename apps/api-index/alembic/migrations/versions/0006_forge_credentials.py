"""Add forge_credentials table, repos/discovery_sources credential_profile_id FKs, and webhook_token_env.

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "forge_credentials",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("forge", sa.Text(), nullable=False),
        sa.Column("auth_kind", sa.Text(), nullable=False),
        sa.Column("api_base_url", sa.Text(), nullable=True),
        sa.Column("token_env", sa.Text(), nullable=True),
        sa.Column("github_app_id", sa.BigInteger(), nullable=True),
        sa.Column("github_app_installation_id", sa.BigInteger(), nullable=True),
        sa.Column("github_app_private_key_env", sa.Text(), nullable=True),
        sa.Column("github_app_private_key_file", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("btrim(name) <> ''", name="forge_credentials_name_check"),
        sa.CheckConstraint("forge IN ('github', 'gitlab')", name="forge_credentials_forge_check"),
        sa.CheckConstraint("auth_kind IN ('pat', 'github_app')", name="forge_credentials_auth_kind_check"),
        sa.CheckConstraint(
            "github_app_id IS NULL OR github_app_id >= 1",
            name="forge_credentials_github_app_id_check",
        ),
        sa.CheckConstraint(
            "github_app_installation_id IS NULL OR github_app_installation_id >= 1",
            name="forge_credentials_github_app_installation_id_check",
        ),
        sa.CheckConstraint(
            "(auth_kind = 'pat' "
            "AND token_env IS NOT NULL AND btrim(token_env) <> '' "
            "AND github_app_id IS NULL "
            "AND github_app_installation_id IS NULL "
            "AND github_app_private_key_env IS NULL "
            "AND github_app_private_key_file IS NULL) "
            "OR (auth_kind = 'github_app' "
            "AND forge = 'github' "
            "AND token_env IS NULL "
            "AND github_app_id IS NOT NULL "
            "AND github_app_installation_id IS NOT NULL "
            "AND ((github_app_private_key_env IS NOT NULL AND btrim(github_app_private_key_env) <> '' "
            "AND github_app_private_key_file IS NULL) "
            "OR (github_app_private_key_file IS NOT NULL AND btrim(github_app_private_key_file) <> '' "
            "AND github_app_private_key_env IS NULL)))",
            name="forge_credentials_config_check",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="forge_credentials_name_key"),
    )

    op.add_column("repos", sa.Column("credential_profile_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "repos_credential_profile_id_fkey",
        "repos",
        "forge_credentials",
        ["credential_profile_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("idx_repos_credential_profile_id", "repos", ["credential_profile_id"], unique=False)
    op.create_check_constraint(
        "repos_credential_profile_exclusivity_check",
        "repos",
        "credential_profile_id IS NULL OR ("
        "forge IN ('github', 'gitlab') "
        "AND token_env IS NULL "
        "AND github_app_id IS NULL "
        "AND github_app_installation_id IS NULL "
        "AND github_app_private_key_env IS NULL "
        "AND github_app_private_key_file IS NULL)",
    )

    op.add_column("discovery_sources", sa.Column("credential_profile_id", sa.BigInteger(), nullable=True))
    op.add_column("discovery_sources", sa.Column("webhook_token_env", sa.Text(), nullable=True))
    op.create_foreign_key(
        "discovery_sources_credential_profile_id_fkey",
        "discovery_sources",
        "forge_credentials",
        ["credential_profile_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "idx_discovery_sources_credential_profile_id",
        "discovery_sources",
        ["credential_profile_id"],
        unique=False,
    )
    op.create_check_constraint(
        "discovery_sources_credential_profile_exclusivity_check",
        "discovery_sources",
        "credential_profile_id IS NULL OR token_env IS NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "discovery_sources_credential_profile_exclusivity_check",
        "discovery_sources",
        type_="check",
    )
    op.drop_index("idx_discovery_sources_credential_profile_id", table_name="discovery_sources")
    op.drop_constraint("discovery_sources_credential_profile_id_fkey", "discovery_sources", type_="foreignkey")
    op.drop_column("discovery_sources", "webhook_token_env")
    op.drop_column("discovery_sources", "credential_profile_id")

    op.drop_constraint("repos_credential_profile_exclusivity_check", "repos", type_="check")
    op.drop_index("idx_repos_credential_profile_id", table_name="repos")
    op.drop_constraint("repos_credential_profile_id_fkey", "repos", type_="foreignkey")
    op.drop_column("repos", "credential_profile_id")

    op.drop_table("forge_credentials")
