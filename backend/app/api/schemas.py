from datetime import datetime
from typing import Annotated, Any, Self

from pydantic import BaseModel, Field, model_validator

from app.enums import HoldKind, MediaKind, MediaSource, MediaStatus, MediaType
from app.models import Media


class Frame(BaseModel):
    skin_ratio: float = Field(ge=0, le=1)
    face_count: int = Field(ge=0)
    est_age: list[Annotated[float, Field(ge=0, le=150)]] = Field(default_factory=list)
    phash: str = Field(pattern=r"^[0-9a-fA-F]{1,64}$")
    motion: float | None = Field(default=None, ge=0)
    ocr_text: str | None = ""
    scene_change: bool = False


class MediaDocument(BaseModel):
    type: MediaType
    source: MediaSource
    prompt: str | None = None
    frames: list[Frame] = Field(min_length=1)

    @model_validator(mode="after")
    def check_shape(self) -> Self:
        if self.type is MediaType.IMAGE and len(self.frames) != 1:
            raise ValueError("an image document has exactly one frame")
        if self.source is MediaSource.GENERATION and not (self.prompt or "").strip():
            raise ValueError("generated media must include the prompt it was made from")
        return self


class MediaAccepted(BaseModel):
    id: str
    status: MediaStatus


class PromptRefused(BaseModel):
    reasons: list[str]


class MediaView(BaseModel):
    id: str
    status: MediaStatus
    reasons: list[str]
    details: list[dict[str, Any]]
    kind: MediaKind
    type: MediaType
    source: MediaSource
    hold_kind: HoldKind | None
    frames_total: int | None
    frames_covered: int | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_media(cls, media: Media) -> Self:
        return cls(
            id=media.id,
            status=media.status,
            reasons=media.reasons,
            details=media.details,
            kind=media.kind,
            type=media.media_type,
            source=media.source,
            hold_kind=media.hold_kind,
            frames_total=media.frames_total,
            frames_covered=media.frames_covered,
            created_at=media.created_at,
            updated_at=media.updated_at,
        )


class ReviewItem(MediaView):
    created_by: str
    rescreen_pending: bool

    @classmethod
    def from_media(cls, media: Media, *, rescreen_pending: bool = False) -> Self:
        view = MediaView.from_media(media)
        return cls(
            **view.model_dump(), created_by=media.created_by, rescreen_pending=rescreen_pending
        )
