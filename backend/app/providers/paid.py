import math
from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Annotated, Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.providers.base import (
    AcceptedForLater,
    ErrorClass,
    FrameKind,
    FrameScores,
    ProviderError,
    ScoredResult,
    ScoreRequest,
)

Score = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class FrameScoresPayload(BaseModel):
    model_config = ConfigDict(strict=True)

    index: int | None = None
    scores: dict[str, Score]


class ScoresPayload(BaseModel):
    model_config = ConfigDict(strict=True)

    media_id: str | None = None
    frames: list[FrameScoresPayload]


def parse_scores(
    payload: Any, *, media_id: str, frame_indices: Sequence[int]
) -> tuple[FrameScores, ...]:
    try:
        parsed = ScoresPayload.model_validate(payload)
    except ValidationError as exc:
        raise ProviderError(
            ErrorClass.MALFORMED, f"invalid scores payload ({exc.error_count()} errors)"
        ) from exc
    if parsed.media_id is not None and parsed.media_id != media_id:
        raise ProviderError(ErrorClass.MALFORMED, "scores belong to another media item")
    if len(parsed.frames) != len(frame_indices):
        raise ProviderError(
            ErrorClass.MALFORMED,
            f"expected scores for {len(frame_indices)} frames, got {len(parsed.frames)}",
        )
    frames = []
    for expected_index, frame in zip(frame_indices, parsed.frames, strict=True):
        if frame.index is not None and frame.index != expected_index:
            raise ProviderError(
                ErrorClass.MALFORMED,
                f"frame order mismatch: expected {expected_index}, got {frame.index}",
            )
        frames.append(FrameScores(index=expected_index, scores=dict(frame.scores)))
    return tuple(frames)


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
        seconds = (retry_at - datetime.now(UTC)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return max(seconds, 0.0)


class PaidApiProvider:
    """Client for the metered moderation API that scores test documents frame by frame."""

    name = "mock"
    accepts = FrameKind.SIGNALS

    def __init__(
        self,
        *,
        base_url: str,
        score_path: str,
        timeout_seconds: float,
        callback_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout_seconds, transport=transport
        )
        self._score_path = score_path
        self._callback_url = callback_url

    async def score(self, request: ScoreRequest) -> ScoredResult | AcceptedForLater:
        body = {
            "media_id": request.media_id,
            "frames": [
                {"index": frame.index, **self._signals(frame.signals)} for frame in request.frames
            ],
            "callback_url": self._callback_url,
        }
        try:
            response = await self._client.post(
                self._score_path,
                json=body,
                headers={"Idempotency-Key": request.idempotency_key},
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(ErrorClass.TIMEOUT, f"no answer in time: {exc!r}") from exc
        except httpx.TransportError as exc:
            raise ProviderError(ErrorClass.SERVER_ERROR, f"unreachable: {exc!r}") from exc
        return self._interpret(
            response, request.media_id, [frame.index for frame in request.frames]
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _signals(signals: Any) -> dict[str, Any]:
        if signals is None:
            raise ValueError("the paid API scores signal frames only")
        return dict(signals)

    @staticmethod
    def _interpret(
        response: httpx.Response, media_id: str, frame_indices: Sequence[int]
    ) -> ScoredResult | AcceptedForLater:
        status = response.status_code
        if status == httpx.codes.ACCEPTED:
            return AcceptedForLater(http_status=status, request_id=_optional_request_id(response))
        if status == httpx.codes.TOO_MANY_REQUESTS:
            raise ProviderError(
                ErrorClass.RATE_LIMITED,
                "rate limited",
                http_status=status,
                retry_after=parse_retry_after(response.headers.get("Retry-After")),
            )
        if status >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise ProviderError(ErrorClass.SERVER_ERROR, f"HTTP {status}", http_status=status)
        if status != httpx.codes.OK:
            raise ProviderError(ErrorClass.CLIENT_ERROR, f"HTTP {status}", http_status=status)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(
                ErrorClass.MALFORMED, "response is not JSON", http_status=status
            ) from exc
        frames = parse_scores(payload, media_id=media_id, frame_indices=frame_indices)
        return ScoredResult(frames=frames, http_status=status)


def _optional_request_id(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    request_id = payload.get("request_id") if isinstance(payload, dict) else None
    return str(request_id) if request_id is not None else None
