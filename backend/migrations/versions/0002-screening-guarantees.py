"""screening guarantees: single paid call per media, full frame coverage, parked jobs

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PUBLISHED_ONLY_WHEN_CHECKED = (
    "status <> 'published' OR reviewed_at IS NOT NULL "
    "OR (screened_at IS NOT NULL AND frames_total > 0 AND frames_covered = frames_total)"
)


def upgrade() -> None:
    op.add_column("media", sa.Column("frames_total", sa.Integer(), nullable=True))
    op.add_column("media", sa.Column("frames_covered", sa.Integer(), nullable=True))
    # NOT VALID: rows published during the incident stay readable until they are re-screened,
    # while every new write is checked.
    op.execute(
        "ALTER TABLE media ADD CONSTRAINT ck_media_published_only_when_checked "
        f"CHECK ({PUBLISHED_ONLY_WHEN_CHECKED}) NOT VALID"
    )

    op.add_column(
        "screening_jobs",
        sa.Column(
            "failure_counts",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column("screening_jobs", sa.Column("parked_provider", sa.String(32), nullable=True))
    op.drop_constraint(op.f("ck_screening_jobs_job_state"), "screening_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_screening_jobs_job_state"),
        "screening_jobs",
        "state IN ('queued', 'running', 'waiting_callback', 'parked', 'done')",
    )
    op.create_index(
        "ix_screening_jobs_parked",
        "screening_jobs",
        ["parked_provider", "updated_at"],
        postgresql_where=sa.text("state = 'parked'"),
    )

    op.add_column(
        "provider_calls",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    # The incident left media scored two or three times. Keep the first scoring of each media
    # item and retire the rest, otherwise the unique index below cannot be built.
    op.execute(
        """
        UPDATE provider_calls
        SET state = 'failed',
            error_class = 'duplicate',
            error = 'duplicate scoring recorded before the single-call guarantee'
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY media_id, provider ORDER BY created_at, id
                ) AS position
                FROM provider_calls
                WHERE state IN ('in_flight', 'accepted', 'succeeded')
            ) AS ranked
            WHERE position > 1
        )
        """
    )
    op.create_index(
        "uq_provider_calls_one_live_call",
        "provider_calls",
        ["media_id", "provider"],
        unique=True,
        postgresql_where=sa.text("state IN ('in_flight', 'accepted', 'succeeded')"),
    )


def downgrade() -> None:
    op.drop_index("uq_provider_calls_one_live_call", table_name="provider_calls")
    op.drop_column("provider_calls", "lease_expires_at")
    op.drop_index("ix_screening_jobs_parked", table_name="screening_jobs")
    op.drop_constraint(op.f("ck_screening_jobs_job_state"), "screening_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_screening_jobs_job_state"),
        "screening_jobs",
        "state IN ('queued', 'running', 'waiting_callback', 'done')",
    )
    op.drop_column("screening_jobs", "parked_provider")
    op.drop_column("screening_jobs", "failure_counts")
    op.drop_constraint(op.f("ck_media_published_only_when_checked"), "media", type_="check")
    op.drop_column("media", "frames_covered")
    op.drop_column("media", "frames_total")
