from datetime import datetime
from typing import Annotated, Any, Self

from fastapi import status
from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from app.enums import HoldKind, MediaKind, MediaSource, MediaStatus, MediaType


def reject_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("text must not contain NUL characters")
    return value


Text = Annotated[str, AfterValidator(reject_nul)]


class Frame(BaseModel):
    skin_ratio: float = Field(ge=0, le=1)
    face_count: int = Field(ge=0)
    est_age: list[Annotated[float, Field(ge=0, le=150)]] = Field(default_factory=list)
    phash: str = Field(pattern=r"^[0-9a-fA-F]{1,64}$")
    motion: float | None = Field(default=None, ge=0)
    ocr_text: Text | None = ""
    scene_change: bool = False


class MediaSubmission(BaseModel):
    source: MediaSource = MediaSource.UPLOAD
    prompt: Text | None = None

    @model_validator(mode="after")
    def require_generation_prompt(self) -> Self:
        if self.source is MediaSource.GENERATION and not (self.prompt or "").strip():
            raise ValueError("generated media must include the prompt it was made from")
        return self


class MediaDocument(MediaSubmission):
    type: MediaType
    frames: list[Frame] = Field(min_length=1)

    @model_validator(mode="after")
    def check_frame_count(self) -> Self:
        if self.type is MediaType.IMAGE and len(self.frames) != 1:
            raise ValueError("an image document has exactly one frame")
        return self


class GenerationPrompt(BaseModel):
    prompt: Text = Field(min_length=1)


class PromptAllowed(BaseModel):
    allowed: bool


class PromptRefused(BaseModel):
    reasons: list[str]


PROMPT_REFUSED_RESPONSE: dict[int | str, dict[str, Any]] = {
    status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": PromptRefused}
}


class MediaAccepted(BaseModel):
    id: str
    status: MediaStatus


class MediaView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    status: MediaStatus
    hold_kind: HoldKind | None
    reasons: list[str]
    details: list[dict[str, Any]]
    is_explicit: bool | None
    kind: MediaKind
    type: MediaType = Field(validation_alias=AliasChoices("media_type", "type"))
    source: MediaSource
    frames_total: int | None
    frames_covered: int | None
    created_at: datetime
    updated_at: datetime


class ReviewItem(MediaView):
    created_by: str
    rescreen_pending: bool = False
