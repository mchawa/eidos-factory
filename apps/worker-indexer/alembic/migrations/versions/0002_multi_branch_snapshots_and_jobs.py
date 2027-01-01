"""Scope snapshot latest/commit uniqueness and queued job coalescing per (repo_id, branch), add repo_poll_state.branch_heads.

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
        "repo_poll_state",
        sa.Column(
            "branch_heads",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )

    op.drop_index(
        "uq_snapshots_repo_latest",
        table_name="snapshots",
        postgresql_where=sa.text("is_latest = TRUE"),
    )
    op.drop_constraint("snapshots_repo_commit_schema_key", "snapshots", type_="unique")
    op.create_unique_constraint(
        "snapshots_repo_branch_commit_schema_key",
        "snapshots",
        ["repo_id", "branch", "commit_sha", "schema_version", "embedding_schema_version"],
    )
    op.create_index(
        "uq_snapshots_repo_branch_latest",
        "snapshots",
        ["repo_id", "branch"],
        unique=True,
        postgresql_where=sa.text("is_latest = TRUE"),
    )
    op.create_index(
        "idx_snapshots_repo_branch_built_at",
        "snapshots",
        ["repo_id", "branch", sa.literal_column("built_at DESC")],
        unique=False,
    )

    op.drop_index(
        "uq_index_jobs_repo_queued",
        table_name="index_jobs",
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "uq_index_jobs_repo_branch_queued",
        "index_jobs",
        ["repo_id", "branch"],
        unique=True,
        postgresql_where=sa.text("status = 'queued'"),
    )


def downgrade() -> None:
    # Cancel older duplicate queued jobs per repo_id before restoring repo-wide unique queued index.
    op.execute(
        sa.text(
            "WITH ranked AS ("
            "  SELECT id, ROW_NUMBER() OVER (PARTITION BY repo_id ORDER BY priority ASC, updated_at DESC, id DESC) AS rn "
            "  FROM index_jobs WHERE status = 'queued'"
            ") "
            "UPDATE index_jobs "
            "SET status = 'cancelled', "
            "    finished_at = NOW(), "
            "    error_message = 'Cancelled during migration downgrade to single-branch queue', "
            "    updated_at = NOW() "
            "WHERE id IN (SELECT id FROM ranked WHERE rn > 1)"
        )
    )
    op.drop_index(
        "uq_index_jobs_repo_branch_queued",
        table_name="index_jobs",
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_index(
        "uq_index_jobs_repo_queued",
        "index_jobs",
        ["repo_id"],
        unique=True,
        postgresql_where=sa.text("status = 'queued'"),
    )

    op.drop_index("idx_snapshots_repo_branch_built_at", table_name="snapshots")
    op.drop_index(
        "uq_snapshots_repo_branch_latest",
        table_name="snapshots",
        postgresql_where=sa.text("is_latest = TRUE"),
    )

    # Deduplicate (repo_id, commit_sha, schema_version, embedding_schema_version) rows before restoring 0001 constraint.
    op.execute(
        sa.text(
            "WITH ranked_dups AS ("
            "  SELECT id, ROW_NUMBER() OVER ("
            "    PARTITION BY repo_id, commit_sha, schema_version, embedding_schema_version "
            "    ORDER BY is_latest DESC, built_at DESC, id DESC"
            "  ) AS rn "
            "  FROM snapshots"
            ") "
            "DELETE FROM snapshots WHERE id IN (SELECT id FROM ranked_dups WHERE rn > 1)"
        )
    )
    # Keep only the single newest is_latest=TRUE snapshot per repo_id before restoring uq_snapshots_repo_latest.
    op.execute(
        sa.text(
            "WITH ranked_latest AS ("
            "  SELECT id, ROW_NUMBER() OVER (PARTITION BY repo_id ORDER BY built_at DESC, id DESC) AS rn "
            "  FROM snapshots WHERE is_latest = TRUE"
            ") "
            "UPDATE snapshots SET is_latest = FALSE WHERE id IN (SELECT id FROM ranked_latest WHERE rn > 1)"
        )
    )
    op.drop_constraint("snapshots_repo_branch_commit_schema_key", "snapshots", type_="unique")
    op.create_unique_constraint(
        "snapshots_repo_commit_schema_key",
        "snapshots",
        ["repo_id", "commit_sha", "schema_version", "embedding_schema_version"],
    )
    op.create_index(
        "uq_snapshots_repo_latest",
        "snapshots",
        ["repo_id"],
        unique=True,
        postgresql_where=sa.text("is_latest = TRUE"),
    )

    op.drop_column("repo_poll_state", "branch_heads")
