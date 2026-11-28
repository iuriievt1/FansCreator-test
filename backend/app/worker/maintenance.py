from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select

from app.config import Settings
from app.database import SessionFactory
from app.enums import ProviderCallState
from app.models import ProviderCall
from app.providers.base import ErrorClass, ProviderError
from app.providers.breaker import GateState, ProviderGates
from app.providers.retry import RetryPolicy
from app.queue import (
    WorkSignal,
    lock_overdue_callback_jobs,
    reclaim_expired_leases,
    requeue_job,
    requeue_parked_jobs,
)
from app.screening.outcomes import fail_call, record_provider_failure

logger = structlog.get_logger(__name__)

PROBE_BATCH_SIZE = 1
CALLBACK_OVERDUE = "no callback before the deadline"


class Maintenance:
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
        self._retry = RetryPolicy.from_settings(settings)
        self._probe_wait = timedelta(seconds=settings.breaker_cooldown_seconds)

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
        async with self._session_factory() as session, session.begin():
            jobs = await lock_overdue_callback_jobs(session, self._settings.recovery_batch_size)
            for job in jobs:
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
                if call is None or call.state is ProviderCallState.SUCCEEDED:
                    requeue_job(job)
                    continue
                error = ProviderError(ErrorClass.TIMEOUT, CALLBACK_OVERDUE)
                fail_call(call, error)
                step = await record_provider_failure(
                    session, job, self._retry, error, call.provider
                )
                logger.warning(
                    "callback.overdue",
                    job_id=job.id,
                    media_id=job.media_id,
                    next_step=type(step).__name__,
                )
        return len(jobs)

    async def _rescreen_after_recovery(self, provider: str) -> int:
        gate = self._gates.for_provider(provider)
        state = await gate.state()
        if state in (GateState.OPEN, GateState.PROBING):
            return 0
        requeued: list[dict[str, Any]] = []
        last_success = await gate.last_success_at() if state is GateState.CLOSED else None
        if last_success is not None:
            requeued = await self._requeue_parked(
                provider, last_success, self._settings.recovery_batch_size
            )
        if not requeued:
            waited = self._probe_wait if state is GateState.CLOSED else timedelta(0)
            requeued = await self._requeue_parked(
                provider, datetime.now(UTC) - waited, PROBE_BATCH_SIZE
            )
        for job in requeued:
            logger.info("job.rescreen_after_outage", provider=provider, breaker=state, **job)
        return len(requeued)

    async def _requeue_parked(
        self, provider: str, parked_before: datetime, limit: int
    ) -> list[dict[str, Any]]:
        async with self._session_factory() as session, session.begin():
            return await requeue_parked_jobs(
                session, provider=provider, parked_before=parked_before, limit=limit
            )
