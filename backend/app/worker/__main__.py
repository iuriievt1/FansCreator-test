import asyncio
import signal

from redis.asyncio import Redis

from app.config import get_settings
from app.database import create_engine, create_session_factory
from app.logs import configure_logging
from app.providers.registry import build_providers
from app.worker.factory import build_worker


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url)
    providers = build_providers(settings)
    worker = build_worker(settings, create_session_factory(engine), redis, providers)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(stop_signal, stop.set)
    try:
        await worker.run(stop)
    finally:
        for provider in providers.values():
            await provider.aclose()
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
