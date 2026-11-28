from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import JobState
from app.models import Media, ScreeningJob, new_id

WORK_AVAILABLE_KEY = "moderation:work-available"
WORK_AVAILABLE_MAX_TOKENS = 1000

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ClaimedJob:
    id: str
    media_id: str
    workspace_id: str
    lease_token: str
    attempt: int


CLAIM_NEXT_JOB = text(
    """
    WITH workspace AS (
        SELECT workspaces.id
        FROM workspaces
        WHERE EXISTS (
            SELECT 1 FROM screening_jobs
            WHERE screening_jobs.workspace_id = workspaces.id
              AND screening_jobs.state = 'queued'
              AND screening_jobs.run_after <= now()
        )
        AND (
            SELECT count(*) FROM screening_jobs
            WHERE screening_jobs.workspace_id = workspaces.id
              AND screening_jobs.state = 'running'
        ) < :max_running_per_workspace
        ORDER BY workspaces.last_served_at NULLS FIRST
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    ), candidate AS (
        SELECT job.id
        FROM screening_jobs AS job
        JOIN workspace ON workspace.id = job.workspace_id
        WHERE job.state = 'queued' AND job.run_after <= now()
        ORDER BY job.run_after, job.created_at
        LIMIT 1
        FOR UPDATE OF job SKIP LOCKED
    ), claimed AS (
        UPDATE screening_jobs AS job
        SET state = 'running',
            lease_token = :lease_token,
            lease_expires_at = now() + make_interval(secs => :lease_seconds),
            attempts = job.attempts + 1,
            updated_at = now()
        FROM candidate
        WHERE job.id = candidate.id
        RETURNING job.id, job.media_id, job.workspace_id, job.lease_token, job.attempts
    ), served AS (
        UPDATE workspaces
        SET last_served_at = clock_timestamp()
        FROM claimed
        WHERE workspaces.id = claimed.workspace_id
    )
    SELECT id, media_id, workspace_id, lease_token, attempts FROM claimed
    """
)

EXTEND_JOB_LEASE = text(
    """
    UPDATE screening_jobs
    SET lease_expires_at = now() + make_interval(secs => :lease_seconds)
    WHERE id = :job_id AND lease_token = :lease_token AND state = 'running'
    RETURNING id
    """
)

EXTEND_PROVIDER_CALL_LEASES = text(
    """
    UPDATE provider_calls
    SET lease_expires_at = now() + make_interval(secs => :lease_seconds)
    WHERE owner_token = :lease_token AND state = 'in_flight'
    """
)

RECLAIM_EXPIRED_LEASES = text(
    """
    UPDATE screening_jobs
    SET state = 'queued',
        lease_token = NULL,
        lease_expires_at = NULL,
        run_after = now(),
        updated_at = now()
    WHERE state = 'running' AND lease_expires_at < now()
    RETURNING id AS job_id, media_id, workspace_id, attempts
    """
)

REQUEUE_PARKED_JOBS = text(
    """
    UPDATE screening_jobs
    SET state = 'queued',
        parked_provider = NULL,
        failure_counts = '{}'::jsonb,
        run_after = now(),
        updated_at = now()
    WHERE id IN (
        SELECT id FROM screening_jobs
        WHERE state = 'parked' AND parked_provider = :provider AND updated_at < :parked_before
        ORDER BY updated_at
        LIMIT :limit
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id AS job_id, media_id, workspace_id
    """
)


def enqueue_screening(session: AsyncSession, media: Media) -> None:
    session.add(
        ScreeningJob(media_id=media.id, workspace_id=media.workspace_id, state=JobState.QUEUED)
    )


async def claim_next_job(
    session: AsyncSession, *, lease_seconds: float, max_running_per_workspace: int
) -> ClaimedJob | None:
    row = (
        await session.execute(
            CLAIM_NEXT_JOB,
            {
                "lease_token": new_id(),
                "lease_seconds": lease_seconds,
                "max_running_per_workspace": max_running_per_workspace,
            },
        )
    ).one_or_none()
    if row is None:
        return None
    return ClaimedJob(
        id=row.id,
        media_id=row.media_id,
        workspace_id=row.workspace_id,
        lease_token=row.lease_token,
        attempt=row.attempts,
    )


async def extend_lease(session: AsyncSession, job: ClaimedJob, *, lease_seconds: float) -> bool:
    parameters = {"job_id": job.id, "lease_token": job.lease_token, "lease_seconds": lease_seconds}
    still_owned = (await session.execute(EXTEND_JOB_LEASE, parameters)).one_or_none() is not None
    await session.execute(EXTEND_PROVIDER_CALL_LEASES, parameters)
    return still_owned


async def lock_owned_job(session: AsyncSession, job: ClaimedJob) -> ScreeningJob | None:
    return await session.scalar(
        select(ScreeningJob)
        .where(
            ScreeningJob.id == job.id,
            ScreeningJob.lease_token == job.lease_token,
            ScreeningJob.state == JobState.RUNNING,
        )
        .with_for_update()
    )


def close_job(job: ScreeningJob, state: JobState) -> None:
    job.state = state
    job.lease_token = None
    job.lease_expires_at = None
    job.callback_deadline = None
    job.parked_provider = None
    if state is JobState.DONE:
        job.finished_at = func.now()


def requeue_job(job: ScreeningJob, delay_seconds: float = 0.0) -> None:
    close_job(job, JobState.QUEUED)
    job.run_after = func.now() + timedelta(seconds=delay_seconds)


def count_failure(job: ScreeningJob, key: str) -> int:
    failures = job.failure_counts.get(key, 0) + 1
    job.failure_counts = {**job.failure_counts, key: failures}
    return failures


async def lock_overdue_callback_jobs(session: AsyncSession, limit: int) -> list[ScreeningJob]:
    result = await session.scalars(
        select(ScreeningJob)
        .where(
            ScreeningJob.state == JobState.WAITING_CALLBACK,
            ScreeningJob.callback_deadline < func.now(),
        )
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list(result.all())


async def reclaim_expired_leases(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (await session.execute(RECLAIM_EXPIRED_LEASES)).mappings().all()
    return [dict(row) for row in rows]


async def requeue_parked_jobs(
    session: AsyncSession, *, provider: str, parked_before: datetime, limit: int
) -> list[dict[str, Any]]:
    rows = await session.execute(
        REQUEUE_PARKED_JOBS,
        {"provider": provider, "parked_before": parked_before, "limit": limit},
    )
    return [dict(row) for row in rows.mappings().all()]


class WorkSignal:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def notify(self) -> None:
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                pipe.lpush(WORK_AVAILABLE_KEY, 1)
                pipe.ltrim(WORK_AVAILABLE_KEY, 0, WORK_AVAILABLE_MAX_TOKENS - 1)
                await pipe.execute()
        except RedisError as error:
            logger.warning("work_signal.notify_failed", error=repr(error))

    async def wait(self, timeout_seconds: float) -> None:
        await self._redis.blpop([WORK_AVAILABLE_KEY], timeout=timeout_seconds)
