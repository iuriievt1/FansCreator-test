from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import func, select, text

from app.api.dependencies import SessionDep
from app.enums import UNFINISHED_JOB_STATES
from app.models import Media, ScreeningJob

router = APIRouter(tags=["ops"])


@router.get("/healthz")
async def healthz(request: Request, session: SessionDep) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    await request.app.state.redis.ping()
    return {"status": "ok"}


@router.get("/ops/metrics")
async def queue_metrics(session: SessionDep) -> dict[str, Any]:
    jobs_by_state = await session.execute(
        select(ScreeningJob.state, func.count()).group_by(ScreeningJob.state)
    )
    oldest_age = await session.scalar(
        select(func.extract("epoch", func.now() - func.min(Media.created_at)))
        .join(ScreeningJob, ScreeningJob.media_id == Media.id)
        .where(ScreeningJob.state.in_(UNFINISHED_JOB_STATES))
    )
    return {
        "jobs_by_state": dict(jobs_by_state.tuples().all()),
        "oldest_waiting_job_age_seconds": None if oldest_age is None else float(oldest_age),
    }
