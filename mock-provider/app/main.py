import asyncio
import hashlib
import hmac
import json
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any

import httpx
import structlog
from fastapi import FastAPI, Header, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.scoring import TruthTable, load_truth, score_frame

logger = structlog.get_logger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    provider_callback_secret: SecretStr
    provider_callback_url: str
    mock_price_per_frame_usd: float = 0.004
    mock_async_frame_threshold: int = 30
    mock_hang_seconds: float = 300.0
    mock_callback_delay_seconds: float = 0.5
    mock_callback_attempts: int = 3
    mock_callback_timeout_seconds: float = 10.0
    mock_rate_limit_retry_after_seconds: int = 2
    mock_truth_file: str | None = None


class Mode(StrEnum):
    OK = "ok"
    SLOW = "slow"
    TIMEOUT = "timeout"
    ERROR = "error"
    RATE_LIMITED = "rate_limited"
    MALFORMED = "malformed"


class ControlRequest(BaseModel):
    mode: Mode
    delay_ms: int = Field(default=0, ge=0)


class ScoreRequest(BaseModel):
    media_id: str
    frames: list[dict[str, Any]] = Field(min_length=1)
    callback_url: str | None = None


@dataclass
class ProviderState:
    mode: Mode = Mode.OK
    delay_ms: int = 0
    scored_calls: Counter[str] = field(default_factory=Counter)
    requests: Counter[str] = field(default_factory=Counter)
    invoice_lines: list[dict[str, Any]] = field(default_factory=list)
    completed: dict[str, dict[str, Any]] = field(default_factory=dict)
    in_progress: dict[str, str] = field(default_factory=dict)
    background: set[asyncio.Task[None]] = field(default_factory=set)


def create_app() -> FastAPI:
    settings = Settings()  # type: ignore[call-arg]
    truth: TruthTable = load_truth(settings.mock_truth_file)
    state = ProviderState()
    secret = settings.provider_callback_secret.get_secret_value().encode()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with httpx.AsyncClient(timeout=settings.mock_callback_timeout_seconds) as client:
            app.state.client = client
            yield
            for task in state.background:
                task.cancel()

    app = FastAPI(title="Moderation API stand-in", lifespan=lifespan)

    def bill_and_score(request: ScoreRequest, request_id: str) -> dict[str, Any]:
        frames = [
            {"index": frame.get("index", position), "scores": score_frame(frame, truth)}
            for position, frame in enumerate(request.frames)
        ]
        amount = round(len(frames) * settings.mock_price_per_frame_usd, 6)
        state.scored_calls[request.media_id] += 1
        state.invoice_lines.append(
            {
                "request_id": request_id,
                "media_id": request.media_id,
                "frames": len(frames),
                "amount_usd": amount,
                "billed_at": datetime.now(UTC).isoformat(),
            }
        )
        logger.info("mock.scored", media_id=request.media_id, frames=len(frames), amount=amount)
        return {"request_id": request_id, "media_id": request.media_id, "frames": frames}

    async def deliver_callback(
        client: httpx.AsyncClient, request: ScoreRequest, request_id: str, key: str
    ) -> None:
        await asyncio.sleep(settings.mock_callback_delay_seconds)
        payload = bill_and_score(request, request_id)
        state.completed[key] = payload
        state.in_progress.pop(key, None)
        body = json.dumps(payload).encode()
        signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
        url = request.callback_url or settings.provider_callback_url
        for attempt in range(1, settings.mock_callback_attempts + 1):
            try:
                response = await client.post(
                    url,
                    content=body,
                    headers={"Content-Type": "application/json", "X-Signature": signature},
                )
                logger.info(
                    "mock.callback_sent",
                    media_id=request.media_id,
                    status=response.status_code,
                    attempt=attempt,
                )
                if response.status_code < httpx.codes.INTERNAL_SERVER_ERROR:
                    return
            except httpx.HTTPError as exc:
                logger.warning("mock.callback_failed", media_id=request.media_id, error=repr(exc))
            await asyncio.sleep(settings.mock_callback_delay_seconds * attempt)

    @app.post("/score")
    async def score(
        request: ScoreRequest,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> Response:
        state.requests[request.media_id] += 1
        mode = state.mode
        if mode is Mode.ERROR:
            return JSONResponse({"error": "internal provider error"}, status_code=500)
        if mode is Mode.RATE_LIMITED:
            return JSONResponse(
                {"error": "rate limited"},
                status_code=429,
                headers={"Retry-After": str(settings.mock_rate_limit_retry_after_seconds)},
            )
        if mode is Mode.TIMEOUT:
            await asyncio.sleep(settings.mock_hang_seconds)
            return JSONResponse({"error": "gateway timeout"}, status_code=504)
        if mode is Mode.SLOW:
            await asyncio.sleep(state.delay_ms / 1000)

        key = idempotency_key or str(uuid.uuid4())
        if key in state.completed:
            return JSONResponse(state.completed[key])
        if key in state.in_progress:
            return JSONResponse(
                {"request_id": state.in_progress[key], "status": "accepted"}, status_code=202
            )

        request_id = str(uuid.uuid4())
        if len(request.frames) > settings.mock_async_frame_threshold:
            state.in_progress[key] = request_id
            task = asyncio.create_task(deliver_callback(app.state.client, request, request_id, key))
            state.background.add(task)
            task.add_done_callback(state.background.discard)
            return JSONResponse(
                {"request_id": request_id, "media_id": request.media_id, "status": "accepted"},
                status_code=202,
            )

        payload = bill_and_score(request, request_id)
        if mode is Mode.MALFORMED:
            return Response(content=b'{"frames": "unavailable"', media_type="application/json")
        state.completed[key] = payload
        return JSONResponse(payload)

    @app.post("/_control")
    async def control(request: ControlRequest) -> dict[str, Any]:
        state.mode = request.mode
        state.delay_ms = request.delay_ms
        logger.info("mock.mode_changed", mode=state.mode, delay_ms=state.delay_ms)
        return {"mode": state.mode, "delay_ms": state.delay_ms}

    @app.get("/_control")
    async def current_mode() -> dict[str, Any]:
        return {"mode": state.mode, "delay_ms": state.delay_ms}

    @app.get("/_stats")
    async def stats() -> dict[str, Any]:
        return {"calls": dict(state.scored_calls), "requests": dict(state.requests)}

    @app.get("/_invoice")
    async def invoice() -> dict[str, Any]:
        billed_frames = sum(line["frames"] for line in state.invoice_lines)
        return {
            "price_per_frame_usd": settings.mock_price_per_frame_usd,
            "billed_frames": billed_frames,
            "total_usd": round(billed_frames * settings.mock_price_per_frame_usd, 6),
            "lines": state.invoice_lines,
        }

    @app.post("/_reset")
    async def reset() -> dict[str, str]:
        for task in state.background:
            task.cancel()
        state.scored_calls.clear()
        state.requests.clear()
        state.invoice_lines.clear()
        state.completed.clear()
        state.in_progress.clear()
        state.mode = Mode.OK
        state.delay_ms = 0
        return {"status": "reset"}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
