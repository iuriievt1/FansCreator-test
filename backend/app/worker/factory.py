from redis.asyncio import Redis

from app.config import Settings
from app.database import SessionFactory
from app.providers.breaker import ProviderGates
from app.providers.registry import ProviderRegistry
from app.queue import WorkSignal
from app.worker.handler import ScreeningHandler
from app.worker.maintenance import Maintenance
from app.worker.runner import Worker


def build_worker(
    settings: Settings,
    session_factory: SessionFactory,
    redis: Redis,
    providers: ProviderRegistry,
) -> Worker:
    gates = ProviderGates(redis, settings)
    work_signal = WorkSignal(redis)
    return Worker(
        settings=settings,
        session_factory=session_factory,
        work_signal=work_signal,
        handler=ScreeningHandler(
            settings=settings, session_factory=session_factory, providers=providers, gates=gates
        ),
        maintenance=Maintenance(
            settings=settings,
            session_factory=session_factory,
            work_signal=work_signal,
            gates=gates,
            provider_names=providers.names,
        ),
    )
