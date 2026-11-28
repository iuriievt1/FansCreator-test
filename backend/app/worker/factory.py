from redis.asyncio import Redis

from app.config import Settings
from app.database import SessionFactory
from app.providers.base import ModerationProvider
from app.queue import WorkSignal
from app.worker.handler import ScreeningHandler
from app.worker.runner import Worker


def build_worker(
    settings: Settings,
    session_factory: SessionFactory,
    redis: Redis,
    providers: dict[str, ModerationProvider],
) -> Worker:
    return Worker(
        settings=settings,
        session_factory=session_factory,
        work_signal=WorkSignal(redis),
        handler=ScreeningHandler(
            settings=settings, session_factory=session_factory, providers=providers
        ),
    )
