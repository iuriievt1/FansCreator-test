import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Annotated, Any, Protocol

import httpx
from pydantic import Field

Score = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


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


class ModerationProvider(Protocol):
    name: str
    accepts: FrameKind

    async def score(self, request: ScoreRequest) -> ScoredResult | AcceptedForLater: ...

    async def aclose(self) -> None: ...


async def post(client: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
    try:
        response = await client.post(url, **kwargs)
    except httpx.TimeoutException as exc:
        raise ProviderError(ErrorClass.TIMEOUT, f"no answer in time: {exc!r}") from exc
    except httpx.RequestError as exc:
        raise ProviderError(ErrorClass.SERVER_ERROR, f"request failed: {exc!r}") from exc
    raise_for_provider_status(response)
    return response


def raise_for_provider_status(response: httpx.Response) -> None:
    status = response.status_code
    if status in (httpx.codes.OK, httpx.codes.ACCEPTED):
        return
    if status == httpx.codes.TOO_MANY_REQUESTS:
        raise ProviderError(
            ErrorClass.RATE_LIMITED,
            "rate limited",
            http_status=status,
            retry_after=parse_retry_after(response.headers.get("Retry-After")),
        )
    error_class = (
        ErrorClass.SERVER_ERROR
        if status >= httpx.codes.INTERNAL_SERVER_ERROR
        else ErrorClass.CLIENT_ERROR
    )
    raise ProviderError(error_class, f"HTTP {status}", http_status=status)


def parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        seconds = (retry_at - datetime.now(UTC)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return max(seconds, 0.0)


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
