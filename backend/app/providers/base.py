from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol


class FrameKind(StrEnum):
    SIGNALS = "signals"
    PIXELS = "pixels"


class ErrorClass(StrEnum):
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    MALFORMED = "malformed"
    CLIENT_ERROR = "client_error"


class ProviderError(Exception):
    def __init__(
        self,
        error_class: ErrorClass,
        message: str,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.http_status = http_status
        self.retry_after = retry_after


@dataclass(frozen=True)
class FramePayload:
    index: int
    signals: Mapping[str, Any] | None = None
    image: bytes | None = None


@dataclass(frozen=True)
class ScoreRequest:
    media_id: str
    idempotency_key: str
    frames: tuple[FramePayload, ...]


@dataclass(frozen=True)
class FrameScores:
    index: int
    scores: Mapping[str, float]
    face_count: int | None = None


@dataclass(frozen=True)
class ScoredResult:
    frames: tuple[FrameScores, ...]
    http_status: int
    model_version: str | None = None


@dataclass(frozen=True)
class AcceptedForLater:
    http_status: int
    request_id: str | None = None


def frames_to_json(
    frames: tuple[FrameScores, ...], model_version: str | None = None
) -> dict[str, Any]:
    return {
        "model_version": model_version,
        "frames": [
            {"index": frame.index, "scores": dict(frame.scores), "face_count": frame.face_count}
            for frame in frames
        ],
    }


def frames_from_json(data: Mapping[str, Any]) -> tuple[FrameScores, ...]:
    return tuple(
        FrameScores(
            index=item["index"],
            scores={label: float(score) for label, score in item["scores"].items()},
            face_count=item.get("face_count"),
        )
        for item in data["frames"]
    )


class ModerationProvider(Protocol):
    name: str
    accepts: FrameKind

    async def score(self, request: ScoreRequest) -> ScoredResult | AcceptedForLater: ...

    async def aclose(self) -> None: ...
