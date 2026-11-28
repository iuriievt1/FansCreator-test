"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def enum_check(column: str, values: Sequence[str], name: str) -> sa.CheckConstraint:
    allowed = ", ".join(f"'{value}'" for value in values)
    return sa.CheckConstraint(f"{column} IN ({allowed})", name=op.f(name))


def timestamp(name: str, *, nullable: bool = False, default_now: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default_now else None,
    )


def upgrade() -> None:
    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        timestamp("last_served_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspaces")),
    )

    op.create_table(
        "memberships",
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "workspace_id", name=op.f("pk_memberships")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_memberships_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        enum_check("role", ("admin", "member"), "ck_memberships_role"),
    )

    op.create_table(
        "media",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("media_type", sa.String(32), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=True),
        sa.Column("frames", postgresql.JSONB(), nullable=True),
        sa.Column("file_path", sa.Text(), nullable=True),
        sa.Column("content_type", sa.String(100), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("hold_kind", sa.String(32), nullable=True),
        sa.Column(
            "reasons", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "details", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("is_explicit", sa.Boolean(), nullable=True),
        timestamp("screened_at", nullable=True),
        sa.Column("reviewed_by", sa.String(64), nullable=True),
        timestamp("reviewed_at", nullable=True),
        timestamp("created_at", default_now=True),
        timestamp("updated_at", default_now=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_media_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        enum_check("kind", ("document", "file"), "ck_media_media_kind"),
        enum_check("media_type", ("image", "video"), "ck_media_media_type"),
        enum_check("source", ("upload", "generation"), "ck_media_media_source"),
        enum_check("status", ("pending", "published", "held", "blocked"), "ck_media_media_status"),
        enum_check("hold_kind", ("content", "system"), "ck_media_hold_kind"),
        sa.CheckConstraint(
            "(status = 'held') = (hold_kind IS NOT NULL)", name=op.f("ck_media_hold_kind_when_held")
        ),
        sa.CheckConstraint(
            "(kind = 'document') = (frames IS NOT NULL)", name=op.f("ck_media_document_has_frames")
        ),
        sa.CheckConstraint(
            "(kind = 'file') = (file_path IS NOT NULL)", name=op.f("ck_media_file_has_path")
        ),
    )
    op.create_index(
        op.f("ix_media_workspace_id_status_created_at"),
        "media",
        ["workspace_id", "status", "created_at"],
    )

    op.create_table(
        "screening_jobs",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("media_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(64), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        timestamp("run_after", default_now=True),
        timestamp("queued_at", default_now=True),
        sa.Column("lease_token", sa.String(36), nullable=True),
        timestamp("lease_expires_at", nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        timestamp("callback_deadline", nullable=True),
        timestamp("created_at", default_now=True),
        timestamp("updated_at", default_now=True),
        timestamp("finished_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_screening_jobs")),
        sa.ForeignKeyConstraint(
            ["media_id"],
            ["media.id"],
            name=op.f("fk_screening_jobs_media_id_media"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_screening_jobs_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("media_id", name=op.f("uq_screening_jobs_media_id")),
        enum_check(
            "state",
            ("queued", "running", "waiting_callback", "done"),
            "ck_screening_jobs_job_state",
        ),
    )
    op.create_index(
        "ix_screening_jobs_ready",
        "screening_jobs",
        ["run_after"],
        postgresql_where=sa.text("state = 'queued'"),
    )
    op.create_index(
        "ix_screening_jobs_leased",
        "screening_jobs",
        ["lease_expires_at"],
        postgresql_where=sa.text("state = 'running'"),
    )

    op.create_table(
        "provider_calls",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("media_id", sa.String(36), nullable=False),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("owner_token", sa.String(36), nullable=False),
        sa.Column("frame_indices", postgresql.JSONB(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_class", sa.String(32), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        timestamp("created_at", default_now=True),
        timestamp("completed_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_calls")),
        sa.ForeignKeyConstraint(
            ["media_id"],
            ["media.id"],
            name=op.f("fk_provider_calls_media_id_media"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["screening_jobs.id"],
            name=op.f("fk_provider_calls_job_id_screening_jobs"),
            ondelete="CASCADE",
        ),
        enum_check(
            "state",
            ("in_flight", "accepted", "succeeded", "failed"),
            "ck_provider_calls_provider_call_state",
        ),
    )
    op.create_index(
        op.f("ix_provider_calls_media_id_provider_created_at"),
        "provider_calls",
        ["media_id", "provider", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("provider_calls")
    op.drop_table("screening_jobs")
    op.drop_table("media")
    op.drop_table("memberships")
    op.drop_table("workspaces")
