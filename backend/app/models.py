import re
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, ClassVar

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.enums import (
    HoldKind,
    JobState,
    MediaKind,
    MediaSource,
    MediaStatus,
    MediaType,
    ProviderCallState,
    Role,
)

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


PUBLISHED_ONLY_WHEN_CHECKED = (
    "status <> 'published' OR reviewed_at IS NOT NULL "
    "OR (screened_at IS NOT NULL AND frames_total > 0 AND frames_covered = frames_total)"
)


def new_id() -> str:
    return str(uuid.uuid4())


def string_enum(enum_class: type[StrEnum]) -> Enum:
    return Enum(
        enum_class,
        name=re.sub(r"(?<!^)(?=[A-Z])", "_", enum_class.__name__).lower(),
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda members: [member.value for member in members],
    )


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map: ClassVar[dict[Any, Any]] = {datetime: DateTime(timezone=True)}


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    verified: Mapped[bool] = mapped_column(Boolean)
    last_served_at: Mapped[datetime | None]


class Membership(Base):
    __tablename__ = "memberships"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[Role] = mapped_column(string_enum(Role))


class Media(Base):
    __tablename__ = "media"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    created_by: Mapped[str] = mapped_column(String(64))
    kind: Mapped[MediaKind] = mapped_column(string_enum(MediaKind))
    media_type: Mapped[MediaType] = mapped_column(string_enum(MediaType))
    source: Mapped[MediaSource] = mapped_column(string_enum(MediaSource))
    prompt: Mapped[str | None] = mapped_column(Text)
    frames: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    file_path: Mapped[str | None] = mapped_column(Text)
    status: Mapped[MediaStatus] = mapped_column(string_enum(MediaStatus))
    hold_kind: Mapped[HoldKind | None] = mapped_column(string_enum(HoldKind))
    reasons: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    details: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    is_explicit: Mapped[bool | None] = mapped_column(Boolean)
    frames_total: Mapped[int | None] = mapped_column(Integer)
    frames_covered: Mapped[int | None] = mapped_column(Integer)
    screened_at: Mapped[datetime | None]
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("(status = 'held') = (hold_kind IS NOT NULL)", name="hold_kind_when_held"),
        CheckConstraint("(kind = 'document') = (frames IS NOT NULL)", name="document_has_frames"),
        CheckConstraint("(kind = 'file') = (file_path IS NOT NULL)", name="file_has_path"),
        CheckConstraint(PUBLISHED_ONLY_WHEN_CHECKED, name="published_only_when_checked"),
        Index(None, "workspace_id", "status", "created_at"),
    )


class ScreeningJob(Base):
    __tablename__ = "screening_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    media_id: Mapped[str] = mapped_column(ForeignKey("media.id", ondelete="CASCADE"), unique=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    state: Mapped[JobState] = mapped_column(string_enum(JobState))
    run_after: Mapped[datetime] = mapped_column(server_default=func.now())
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_expires_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    failure_counts: Mapped[dict[str, int]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    parked_provider: Mapped[str | None] = mapped_column(String(32))
    last_error: Mapped[str | None] = mapped_column(Text)
    callback_deadline: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        Index(
            "ix_screening_jobs_ready",
            "run_after",
            postgresql_where=text("state = 'queued'"),
        ),
        Index(
            "ix_screening_jobs_workspace_ready",
            "workspace_id",
            "run_after",
            postgresql_where=text("state = 'queued'"),
        ),
        Index(
            "ix_screening_jobs_workspace_running",
            "workspace_id",
            postgresql_where=text("state = 'running'"),
        ),
        Index(
            "ix_screening_jobs_leased",
            "lease_expires_at",
            postgresql_where=text("state = 'running'"),
        ),
        Index(
            "ix_screening_jobs_parked",
            "parked_provider",
            "updated_at",
            postgresql_where=text("state = 'parked'"),
        ),
    )


class ProviderCall(Base):
    __tablename__ = "provider_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    media_id: Mapped[str] = mapped_column(ForeignKey("media.id", ondelete="CASCADE"))
    job_id: Mapped[str] = mapped_column(ForeignKey("screening_jobs.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(32))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    state: Mapped[ProviderCallState] = mapped_column(string_enum(ProviderCallState))
    owner_token: Mapped[str] = mapped_column(String(36))
    lease_expires_at: Mapped[datetime | None]
    frame_indices: Mapped[list[int]] = mapped_column(JSONB)
    http_status: Mapped[int | None] = mapped_column(Integer)
    error_class: Mapped[str | None] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    completed_at: Mapped[datetime | None]

    __table_args__ = (
        Index(None, "media_id", "provider", "created_at"),
        Index(None, "job_id"),
        Index(
            "ix_provider_calls_in_flight_owner",
            "owner_token",
            postgresql_where=text("state = 'in_flight'"),
        ),
        Index(
            "uq_provider_calls_one_live_call",
            "media_id",
            "provider",
            unique=True,
            postgresql_where=text("state IN ('in_flight', 'accepted', 'succeeded')"),
        ),
    )
