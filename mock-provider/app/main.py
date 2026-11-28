import asyncio
import hashlib
import hmac
import json
import logging
import sys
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
from pydantic import BaseModel, Field

from app.config import Settings
from app.scoring import TruthTable, load_truth, score_frame

logger = structlog.get_logger(__name__)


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


def configure_logging(level: str) -> None:
    numeric_level = logging.getLevelNamesMapping()[level.upper()]
    logging.basicConfig(level=numeric_level, stream=sys.stdout, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
    )


def create_app() -> FastAPI:
    settings = Settings()
    configure_logging(settings.log_level)
    truth: TruthTable = load_truth(settings.mock_truth_file)
    state = ProviderState()
    secret = settings.provider_callback_secret.get_secret_value().encode()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with httpx.AsyncClient(timeout=settings.mock_callback_timeout_seconds) as client:
            app.state.client = client
            yield
            await cancel_background()

    app = FastAPI(title="Moderation API stand-in", lifespan=lifespan)

    async def cancel_background() -> None:
        for task in state.background:
            task.cancel()
        await asyncio.gather(*state.background, return_exceptions=True)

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
        client: httpx.AsyncClient, request: ScoreRequest, request_id: str, key: str | None
    ) -> None:
        await asyncio.sleep(settings.mock_callback_delay_seconds)
        payload = bill_and_score(request, request_id)
        if key is not None:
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
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                logger.warning("mock.callback_failed", media_id=request.media_id, error=repr(exc))
            if attempt < settings.mock_callback_attempts:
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
        if mode is Mode.MALFORMED:
            return Response(content=b'{"frames": "unavailable"', media_type="application/json")
        if mode is Mode.SLOW:
            await asyncio.sleep(state.delay_ms / 1000)

        key = idempotency_key
        if key in state.completed:
            return JSONResponse(state.completed[key])
        if key in state.in_progress:
            return accepted(state.in_progress[key], request.media_id)

        request_id = str(uuid.uuid4())
        if len(request.frames) > settings.mock_async_frame_threshold:
            if key is not None:
                state.in_progress[key] = request_id
            task = asyncio.create_task(deliver_callback(app.state.client, request, request_id, key))
            state.background.add(task)
            task.add_done_callback(state.background.discard)
            return accepted(request_id, request.media_id)

        payload = bill_and_score(request, request_id)
        if key is not None:
            state.completed[key] = payload
        return JSONResponse(payload)

    @app.post("/_control")
    async def control(request: ControlRequest) -> dict[str, Any]:
        state.mode = request.mode
        state.delay_ms = request.delay_ms
        logger.info("mock.mode_changed", mode=state.mode, delay_ms=state.delay_ms)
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
        await cancel_background()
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


def accepted(request_id: str, media_id: str) -> JSONResponse:
    return JSONResponse(
        {"request_id": request_id, "media_id": media_id, "status": "accepted"}, status_code=202
    )
