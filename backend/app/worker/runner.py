import asyncio
from typing import Protocol

import structlog
from sqlalchemy import case, func, update

from app.config import Settings
from app.database import SessionFactory
from app.enums import JobState
from app.models import ScreeningJob
from app.queue import ClaimedJob, WorkSignal, claim_next_job, reclaim_expired_leases

logger = structlog.get_logger(__name__)

JOB_CONTEXT_KEYS = ("job_id", "media_id", "workspace_id", "attempt")


class JobHandler(Protocol):
    async def run(self, job: ClaimedJob) -> None: ...


class Worker:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: SessionFactory,
        work_signal: WorkSignal,
        handler: JobHandler,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._work_signal = work_signal
        self._handler = handler

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("worker.started", concurrency=self._settings.worker_concurrency)
        async with asyncio.TaskGroup() as group:
            for slot in range(self._settings.worker_concurrency):
                group.create_task(self._run_slot(slot, stop))
            group.create_task(self._run_maintenance(stop))
        logger.info("worker.stopped")

    async def process_next(self) -> bool:
        async with self._session_factory() as session, session.begin():
            job = await claim_next_job(session, lease_seconds=self._settings.job_lease_seconds)
        if job is None:
            return False
        structlog.contextvars.bind_contextvars(
            job_id=job.id, media_id=job.media_id, workspace_id=job.workspace_id, attempt=job.attempt
        )
        try:
            logger.info("job.claimed")
            await self._handler.run(job)
        except Exception as exc:
            logger.exception("job.failed")
            await self._release_after_failure(job, exc)
        finally:
            structlog.contextvars.unbind_contextvars(*JOB_CONTEXT_KEYS)
        return True

    async def run_maintenance_once(self) -> None:
        async with self._session_factory() as session, session.begin():
            reclaimed = await reclaim_expired_leases(session)
        for job in reclaimed:
            logger.warning("job.lease_expired_requeued", **job)
        if reclaimed:
            await self._work_signal.notify()

    async def _run_slot(self, slot: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                processed = await self.process_next()
                if not processed:
                    await self._work_signal.wait(self._settings.worker_idle_wait_seconds)
            except Exception:
                logger.exception("worker.slot_error", slot=slot)
                await asyncio.sleep(self._settings.worker_idle_wait_seconds)

    async def _run_maintenance(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.run_maintenance_once()
            except Exception:
                logger.exception("worker.maintenance_error")
            await asyncio.sleep(self._settings.maintenance_interval_seconds)

    async def _release_after_failure(self, job: ClaimedJob, error: Exception) -> None:
        exhausted = ScreeningJob.attempts >= self._settings.job_max_attempts
        async with self._session_factory() as session, session.begin():
            await session.execute(
                update(ScreeningJob)
                .where(ScreeningJob.id == job.id, ScreeningJob.lease_token == job.lease_token)
                .values(
                    state=case((exhausted, JobState.DONE), else_=JobState.QUEUED),
                    run_after=func.now()
                    + func.make_interval(0, 0, 0, 0, 0, 0, self._settings.job_retry_delay_seconds),
                    lease_token=None,
                    lease_expires_at=None,
                    last_error=repr(error),
                    finished_at=case((exhausted, func.now()), else_=None),
                )
            )
