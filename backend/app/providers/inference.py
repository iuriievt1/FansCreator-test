from itertools import batched

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import MODEL_SERVICE_PROVIDER
from app.providers.base import (
    ErrorClass,
    FrameKind,
    FramePayload,
    FrameScores,
    ProviderError,
    Score,
    ScoredResult,
    ScoreRequest,
    raise_for_provider_status,
)


class InferenceFrame(BaseModel):
    model_config = ConfigDict(strict=True)

    scores: dict[str, Score]
    face_count: int = Field(ge=0)


class InferenceResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    model_version: str
    frames: list[InferenceFrame]


class InferenceProvider:
    """Client for the bundled model service that scores real image frames on CPU.

    It returns scores only for the labels its models cover; the decision step treats every other
    label as unscored, never as safe.
    """

    name = MODEL_SERVICE_PROVIDER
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
        model_version: str | None = None
        for batch in batched(request.frames, self._batch_size):
            parsed = await self._score_batch(batch)
            model_version = parsed.model_version
            scored.extend(
                FrameScores(index=frame.index, scores=result.scores, face_count=result.face_count)
                for frame, result in zip(batch, parsed.frames, strict=True)
            )
        return ScoredResult(
            frames=tuple(scored), http_status=httpx.codes.OK, model_version=model_version
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _score_batch(self, batch: tuple[FramePayload, ...]) -> InferenceResponse:
        files = [
            ("files", (f"{frame.index}.jpg", self._image(frame), "image/jpeg")) for frame in batch
        ]
        try:
            response = await self._client.post("/v1/score", files=files)
        except httpx.TimeoutException as exc:
            raise ProviderError(ErrorClass.TIMEOUT, f"no answer in time: {exc!r}") from exc
        except httpx.TransportError as exc:
            raise ProviderError(ErrorClass.SERVER_ERROR, f"unreachable: {exc!r}") from exc
        raise_for_provider_status(response)
        try:
            parsed = InferenceResponse.model_validate(response.json())
        except (ValueError, ValidationError) as exc:
            raise ProviderError(
                ErrorClass.MALFORMED, "invalid model service response", http_status=200
            ) from exc
        if len(parsed.frames) != len(batch):
            raise ProviderError(
                ErrorClass.MALFORMED,
                f"expected {len(batch)} frames, got {len(parsed.frames)}",
                http_status=response.status_code,
            )
        return parsed

    @staticmethod
    def _image(frame: FramePayload) -> bytes:
        if frame.image is None:
            raise ValueError("the model service scores image frames only")
        return frame.image
