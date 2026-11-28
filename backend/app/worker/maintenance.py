import structlog
from sqlalchemy import func, select

from app.config import Settings
from app.database import SessionFactory
from app.enums import JobState, ProviderCallState
from app.models import Media, ProviderCall
from app.providers.breaker import GateState, ProviderGates
from app.queue import (
    WorkSignal,
    lock_overdue_callback_jobs,
    reclaim_expired_leases,
    requeue_parked_jobs,
)
from app.screening.outcomes import hold_for_system, is_screenable
from app.screening.reasons import SystemReason

logger = structlog.get_logger(__name__)

PROBE_BATCH_SIZE = 1


class Maintenance:
    """Periodic upkeep that every worker runs; each step is safe to run concurrently."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: SessionFactory,
        work_signal: WorkSignal,
        gates: ProviderGates,
        provider_names: tuple[str, ...],
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._work_signal = work_signal
        self._gates = gates
        self._provider_names = provider_names

    async def run_once(self) -> None:
        woken = await self._reclaim_expired_leases()
        woken += await self._expire_overdue_callbacks()
        for provider in self._provider_names:
            woken += await self._rescreen_after_recovery(provider)
        if woken:
            await self._work_signal.notify()

    async def _reclaim_expired_leases(self) -> int:
        async with self._session_factory() as session, session.begin():
            reclaimed = await reclaim_expired_leases(session)
        for job in reclaimed:
            logger.warning("job.lease_expired_requeued", **job)
        return len(reclaimed)

    async def _expire_overdue_callbacks(self) -> int:
        requeued = 0
        async with self._session_factory() as session, session.begin():
            for job in await lock_overdue_callback_jobs(
                session, self._settings.recovery_batch_size
            ):
                call = await session.scalar(
                    select(ProviderCall)
                    .where(
                        ProviderCall.job_id == job.id,
                        ProviderCall.state.in_(
                            (ProviderCallState.ACCEPTED, ProviderCallState.SUCCEEDED)
                        ),
                    )
                    .with_for_update()
                )
                job.callback_deadline = None
                if call is None or call.state is ProviderCallState.SUCCEEDED:
                    job.state = JobState.QUEUED
                    job.run_after = func.now()
                    requeued += 1
                    continue
                call.state = ProviderCallState.FAILED
                call.error_class = "callback_timeout"
                call.error = "no callback before the deadline"
                call.completed_at = func.now()
                media = await session.get(Media, job.media_id, with_for_update=True)
                if media is not None and is_screenable(media):
                    hold_for_system(media, SystemReason.PROVIDER_TIMEOUT, error="callback overdue")
                job.state = JobState.PARKED
                job.parked_provider = call.provider
                logger.warning("callback.overdue", job_id=job.id, media_id=job.media_id)
        return requeued

    async def _rescreen_after_recovery(self, provider: str) -> int:
        state = await self._gates.for_provider(provider).state()
        if state is GateState.OPEN:
            return 0
        limit = (
            self._settings.recovery_batch_size if state is GateState.CLOSED else PROBE_BATCH_SIZE
        )
        async with self._session_factory() as session, session.begin():
            requeued = await requeue_parked_jobs(session, provider=provider, limit=limit)
        for job in requeued:
            logger.info("job.rescreen_after_outage", provider=provider, breaker=state, **job)
        return len(requeued)
