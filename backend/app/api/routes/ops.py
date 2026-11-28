from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import func, select, text

from app.api.dependencies import SessionDep
from app.models import Media, ScreeningJob

router = APIRouter(tags=["ops"])

OLDEST_WAITING_JOB_AGE = text(
    """
    SELECT EXTRACT(EPOCH FROM now() - min(queued_at))
    FROM screening_jobs
    WHERE state IN ('queued', 'running', 'waiting_callback')
    """
)


@router.get("/healthz")
async def healthz(request: Request, session: SessionDep) -> dict[str, str]:
    await session.execute(text("SELECT 1"))
    await request.app.state.redis.ping()
    return {"status": "ok"}


@router.get("/ops/metrics")
async def queue_metrics(session: SessionDep) -> dict[str, Any]:
    jobs_by_state = dict(
        (
            await session.execute(
                select(ScreeningJob.state, func.count()).group_by(ScreeningJob.state)
            )
        ).all()
    )
    media_rows = (
        await session.execute(
            select(Media.workspace_id, Media.status, func.count()).group_by(
                Media.workspace_id, Media.status
            )
        )
    ).all()
    media_by_workspace: dict[str, dict[str, int]] = {}
    for workspace_id, media_status, count in media_rows:
        media_by_workspace.setdefault(workspace_id, {})[media_status] = count
    oldest_age = await session.scalar(OLDEST_WAITING_JOB_AGE)
    return {
        "jobs_by_state": jobs_by_state,
        "media_by_workspace": media_by_workspace,
        "oldest_waiting_job_age_seconds": float(oldest_age) if oldest_age is not None else None,
    }
