from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from redis.asyncio import Redis

from app.api.routes import callbacks, media, ops, review
from app.config import Settings, get_settings
from app.database import create_engine, create_session_factory
from app.logs import configure_logging
from app.queue import WorkSignal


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
        try:
            yield
        finally:
            await redis.aclose()
            await engine.dispose()

    app = FastAPI(title="Content moderation", lifespan=lifespan)
    app.include_router(media.router)
    app.include_router(review.router)
    app.include_router(callbacks.router)
    app.include_router(ops.router)
    return app
