from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes import callbacks, generations, media, ops, review
from app.config import Settings, get_settings
from app.database import create_engine, create_session_factory
from app.logs import configure_logging
from app.queue import WorkSignal
from app.screening.prompts import PromptPolicy

logger = structlog.get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    configure_logging(app_settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(app_settings)
        redis = Redis.from_url(app_settings.redis_url)
        app.state.settings = app_settings
        app.state.session_factory = create_session_factory(engine)
        app.state.redis = redis
        app.state.work_signal = WorkSignal(redis)
        app.state.prompt_policy = PromptPolicy.load(adult_age=app_settings.adult_age)
        try:
            yield
        finally:
            await redis.aclose()
            await engine.dispose()

    app = FastAPI(title="Content moderation", lifespan=lifespan)
    app.add_exception_handler(SQLAlchemyError, dependency_unavailable)
    app.add_exception_handler(RedisError, dependency_unavailable)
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
