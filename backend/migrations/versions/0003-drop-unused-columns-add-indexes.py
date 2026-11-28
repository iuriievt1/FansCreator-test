"""drop unused columns, index job claims and provider call lookups"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("media", "content_type")
    op.drop_column("screening_jobs", "queued_at")
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_screening_jobs_workspace_ready",
            "screening_jobs",
            ["workspace_id", "run_after"],
            postgresql_where=sa.text("state = 'queued'"),
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_screening_jobs_workspace_running",
            "screening_jobs",
            ["workspace_id"],
            postgresql_where=sa.text("state = 'running'"),
            postgresql_concurrently=True,
        )
        op.create_index(
            op.f("ix_provider_calls_job_id"),
            "provider_calls",
            ["job_id"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_provider_calls_in_flight_owner",
            "provider_calls",
            ["owner_token"],
            postgresql_where=sa.text("state = 'in_flight'"),
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    op.drop_index("ix_provider_calls_in_flight_owner", table_name="provider_calls")
    op.drop_index(op.f("ix_provider_calls_job_id"), table_name="provider_calls")
    op.drop_index("ix_screening_jobs_workspace_running", table_name="screening_jobs")
    op.drop_index("ix_screening_jobs_workspace_ready", table_name="screening_jobs")
    op.add_column(
        "screening_jobs",
        sa.Column(
            "queued_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.add_column("media", sa.Column("content_type", sa.String(100), nullable=True))
