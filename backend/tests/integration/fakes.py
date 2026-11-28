import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx
import respx

from app.screening.labels import ALL_LABELS

DEFAULT_SCORE = 0.01
WAIT_FOR_CALLS_SECONDS = 5.0


class Behaviour(StrEnum):
    SCORE = "score"
    TIMEOUT = "timeout"
    SERVER_ERROR = "server_error"
    RATE_LIMITED = "rate_limited"
    MALFORMED = "malformed"
    ACCEPT_FOR_CALLBACK = "accept_for_callback"


@dataclass(frozen=True)
class RecordedCall:
    media_id: str
    idempotency_key: str | None
    frame_indices: list[int]


class FakePaidApi:
    """Records every call, bills each scoring and replays responses for a repeated key."""

    def __init__(self, router: respx.MockRouter, url: str) -> None:
        self.calls: list[RecordedCall] = []
        self.billed_scorings: Counter[str] = Counter()
        self.billed_frames = 0
        self.behaviour = Behaviour.SCORE
        self._scores_by_phash: dict[str, dict[str, float]] = {}
        self._replays: dict[str, dict[str, Any]] = {}
        self._gate: asyncio.Event | None = None
        self._call_recorded = asyncio.Condition()
        router.post(url).mock(side_effect=self._handle)

    def set_scores(self, phash: str, **scores: float) -> None:
        self._scores_by_phash[phash] = scores

    def hold_responses(self) -> None:
        self._gate = asyncio.Event()

    def release_responses(self) -> None:
        if self._gate is not None:
            self._gate.set()

    def calls_for(self, media_id: str) -> list[RecordedCall]:
        return [call for call in self.calls if call.media_id == media_id]

    async def wait_for_calls(self, count: int) -> None:
        async with asyncio.timeout(WAIT_FOR_CALLS_SECONDS), self._call_recorded:
            await self._call_recorded.wait_for(lambda: len(self.calls) >= count)

    def score_body(self, body: dict[str, Any]) -> dict[str, Any]:
        return {
            "media_id": body["media_id"],
            "frames": [
                {"index": frame["index"], "scores": self._scores_for(frame)}
                for frame in body["frames"]
            ],
        }

    def _scores_for(self, frame: dict[str, Any]) -> dict[str, float]:
        scores = dict.fromkeys(ALL_LABELS, DEFAULT_SCORE)
        scores.update(self._scores_by_phash.get(frame["phash"], {}))
        return {str(label): score for label, score in scores.items()}

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        key = request.headers.get("Idempotency-Key")
        async with self._call_recorded:
            self.calls.append(
                RecordedCall(
                    media_id=body["media_id"],
                    idempotency_key=key,
                    frame_indices=[frame["index"] for frame in body["frames"]],
                )
            )
            self._call_recorded.notify_all()
        if self._gate is not None:
            await self._gate.wait()

        match self.behaviour:
            case Behaviour.TIMEOUT:
                raise httpx.ReadTimeout("provider did not answer", request=request)
            case Behaviour.SERVER_ERROR:
                return httpx.Response(500, json={"error": "internal provider error"})
            case Behaviour.RATE_LIMITED:
                return httpx.Response(429, headers={"Retry-After": "0"}, json={})
            case Behaviour.MALFORMED:
                return httpx.Response(200, content=b'{"frames": "unavailable"')
            case Behaviour.ACCEPT_FOR_CALLBACK:
                return httpx.Response(202, json={"request_id": "async-1", "status": "accepted"})

        if key is not None and key in self._replays:
            return httpx.Response(200, json=self._replays[key])
        payload = self.score_body(body)
        self.billed_scorings[body["media_id"]] += 1
        self.billed_frames += len(body["frames"])
        if key is not None:
            self._replays[key] = payload
        return httpx.Response(200, json=payload)
