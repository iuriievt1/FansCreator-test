import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import structlog

from app.config import Settings
from app.database import SessionFactory
from app.providers.retry import UNEXPECTED_ERROR, RetryPolicy
from app.queue import (
    ClaimedJob,
    WorkSignal,
    claim_next_job,
    count_failure,
    extend_lease,
    lock_owned_job,
)
from app.screening.outcomes import follow_step
from app.worker.handler import ScreeningHandler
from app.worker.maintenance import Maintenance

logger = structlog.get_logger(__name__)


class Worker:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: SessionFactory,
        work_signal: WorkSignal,
        handler: ScreeningHandler,
        maintenance: Maintenance,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._work_signal = work_signal
        self._handler = handler
        self._maintenance = maintenance
        self._retry = RetryPolicy.from_settings(settings)

    async def run(self, stop: asyncio.Event) -> None:
        logger.info("worker.started", concurrency=self._settings.worker_concurrency)
        async with asyncio.TaskGroup() as group:
            for slot in range(self._settings.worker_concurrency):
                group.create_task(self._run_slot(slot, stop))
            group.create_task(self._run_maintenance(stop))
        logger.info("worker.stopped")

    async def process_next(self) -> bool:
        async with self._session_factory() as session, session.begin():
            job = await claim_next_job(
                session,
                lease_seconds=self._settings.job_lease_seconds,
                max_running_per_workspace=self._settings.worker_max_running_per_workspace,
            )
        if job is None:
            return False
        with structlog.contextvars.bound_contextvars(
            job_id=job.id, media_id=job.media_id, workspace_id=job.workspace_id, attempt=job.attempt
        ):
            try:
                logger.info("job.claimed")
                async with self._heartbeat(job):
                    await self._handler.run(job)
            except Exception as error:
                logger.exception("job.unexpected_error")
                await self._after_unexpected_error(job, error)
        return True

    async def run_maintenance_once(self) -> None:
        await self._maintenance.run_once()

    @asynccontextmanager
    async def _heartbeat(self, job: ClaimedJob) -> AsyncIterator[None]:
        task = asyncio.create_task(self._extend_lease_until_cancelled(job))
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _extend_lease_until_cancelled(self, job: ClaimedJob) -> None:
        while True:
            await asyncio.sleep(self._settings.job_heartbeat_seconds)
            try:
                async with self._session_factory() as session, session.begin():
                    still_owned = await extend_lease(
                        session, job, lease_seconds=self._settings.job_lease_seconds
                    )
            except Exception:
                logger.exception("job.heartbeat_failed")
                continue
            if not still_owned:
                logger.warning("job.lease_lost", step="heartbeat")
                return

    async def _after_unexpected_error(self, job: ClaimedJob, error: Exception) -> None:
        async with self._session_factory() as session, session.begin():
            owned = await lock_owned_job(session, job)
            if owned is None:
                return
            failures = count_failure(owned, UNEXPECTED_ERROR)
            owned.last_error = repr(error)
            step = self._retry.after_unexpected_error(failures)
            await follow_step(session, owned, step, provider=None)
        logger.warning(
            "job.after_unexpected_error", failures=failures, next_step=type(step).__name__
        )

    async def _run_slot(self, slot: int, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                if not await self.process_next():
                    await self._work_signal.wait(self._settings.worker_idle_wait_seconds)
            except Exception:
                logger.exception("worker.slot_error", slot=slot)
                await asyncio.sleep(self._settings.worker_idle_wait_seconds)

    async def _run_maintenance(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self._maintenance.run_once()
            except Exception:
                logger.exception("worker.maintenance_error")
            await asyncio.sleep(self._settings.maintenance_interval_seconds)
