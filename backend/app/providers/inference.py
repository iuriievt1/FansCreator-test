from itertools import batched

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import ProviderName
from app.providers.base import (
    ErrorClass,
    FrameKind,
    FramePayload,
    FrameScores,
    ProviderError,
    Score,
    ScoredResult,
    ScoreRequest,
    post,
)

SCORE_PATH = "/v1/score"


class InferenceFrame(BaseModel):
    model_config = ConfigDict(strict=True)

    scores: dict[str, Score]
    face_count: int = Field(ge=0)


class InferenceResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    model_version: str
    frames: list[InferenceFrame]


class InferenceProvider:
    name = ProviderName.MODEL_SERVICE
    accepts = FrameKind.PIXELS

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float,
        batch_size: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout_seconds, transport=transport
        )
        self._batch_size = batch_size

    async def score(self, request: ScoreRequest) -> ScoredResult:
        scored: list[FrameScores] = []
        model_version = None
        status = httpx.codes.OK
        for batch in batched(request.frames, self._batch_size):
            files = [
                ("files", (f"{frame.index}.jpg", _image(frame), "image/jpeg")) for frame in batch
            ]
            response = await post(self._client, SCORE_PATH, files=files)
            status = response.status_code
            parsed = _parse(response, len(batch))
            model_version = parsed.model_version
            scored.extend(
                FrameScores(index=frame.index, scores=result.scores, face_count=result.face_count)
                for frame, result in zip(batch, parsed.frames, strict=True)
            )
        return ScoredResult(frames=tuple(scored), http_status=status, model_version=model_version)

    async def aclose(self) -> None:
        await self._client.aclose()


def _parse(response: httpx.Response, expected_frames: int) -> InferenceResponse:
    try:
        parsed = InferenceResponse.model_validate(response.json())
    except (ValueError, ValidationError) as exc:
        raise ProviderError(
            ErrorClass.MALFORMED, "invalid model service response", http_status=response.status_code
        ) from exc
    if len(parsed.frames) != expected_frames:
        raise ProviderError(
            ErrorClass.MALFORMED,
            f"expected {expected_frames} frames, got {len(parsed.frames)}",
            http_status=response.status_code,
        )
    return parsed


def _image(frame: FramePayload) -> bytes:
    if frame.image is None:
        raise ValueError("the model service scores image frames only")
    return frame.image
