from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
import structlog
from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.api.guard import PromptGuard, PromptRefusedError
from app.api.routes import callbacks, generations, media, ops, review
from app.api.schemas import PromptRefused
from app.config import Settings, get_settings
from app.database import create_engine, create_session_factory
from app.logs import configure_logging
from app.queue import WorkSignal
from app.screening.prompts import PromptPolicy

logger = structlog.get_logger(__name__)

DEPENDENCY_FAILURES = (
    OperationalError,
    InterfaceError,
    PoolTimeoutError,
    RedisConnectionError,
    RedisTimeoutError,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    configure_logging(app_settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await anyio.Path(app_settings.upload_dir).mkdir(parents=True, exist_ok=True)
        engine = create_engine(app_settings)
        redis = Redis.from_url(app_settings.redis_url)
        app.state.settings = app_settings
        app.state.session_factory = create_session_factory(engine)
        app.state.redis = redis
        app.state.work_signal = WorkSignal(redis)
        app.state.prompt_guard = PromptGuard(
            policy=PromptPolicy.load(adult_age=app_settings.adult_age),
            max_chars=app_settings.prompt_max_chars,
        )
        try:
            yield
        finally:
            await redis.aclose()
            await engine.dispose()

    app = FastAPI(
        title="Content moderation",
        lifespan=lifespan,
        max_body_size=app_settings.upload_max_bytes,
    )
    for failure in DEPENDENCY_FAILURES:
        app.add_exception_handler(failure, dependency_unavailable)
    app.add_exception_handler(PromptRefusedError, prompt_refused)
    app.include_router(media.router)
    app.include_router(generations.router)
    app.include_router(review.router)
    app.include_router(callbacks.router)
    app.include_router(ops.router)
    return app


async def dependency_unavailable(request: Request, error: Exception) -> JSONResponse:
    logger.error("request.dependency_failed", path=request.url.path, exc_info=error)
    return JSONResponse(
        {"detail": "service temporarily unavailable, try again"},
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


async def prompt_refused(request: Request, error: PromptRefusedError) -> JSONResponse:
    return JSONResponse(
        PromptRefused(reasons=list(error.reasons)).model_dump(),
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )
