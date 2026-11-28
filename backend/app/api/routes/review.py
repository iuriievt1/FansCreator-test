import structlog
from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AdminDep, Caller, SessionDep
from app.api.schemas import MediaView, ReviewItem
from app.enums import JobState, MediaStatus
from app.models import Media, ScreeningJob

router = APIRouter(tags=["review"])
logger = structlog.get_logger(__name__)

RESCREEN_PENDING_STATES = (
    JobState.QUEUED,
    JobState.RUNNING,
    JobState.WAITING_CALLBACK,
    JobState.PARKED,
)


@router.get("/review", response_model=list[ReviewItem])
async def list_held_media(caller: AdminDep, session: SessionDep) -> list[ReviewItem]:
    rows = await session.execute(
        select(Media, ScreeningJob.state)
        .outerjoin(ScreeningJob, ScreeningJob.media_id == Media.id)
        .where(Media.workspace_id == caller.workspace_id, Media.status == MediaStatus.HELD)
        .order_by(Media.created_at)
    )
    return [
        ReviewItem.from_media(media, rescreen_pending=job_state in RESCREEN_PENDING_STATES)
        for media, job_state in rows.all()
    ]


@router.post("/review/{media_id}/approve", response_model=MediaView)
async def approve_media(media_id: str, caller: AdminDep, session: SessionDep) -> MediaView:
    return await record_review(session, caller, media_id, MediaStatus.PUBLISHED)


@router.post("/review/{media_id}/reject", response_model=MediaView)
async def reject_media(media_id: str, caller: AdminDep, session: SessionDep) -> MediaView:
    return await record_review(session, caller, media_id, MediaStatus.BLOCKED)


async def record_review(
    session: AsyncSession, caller: Caller, media_id: str, outcome: MediaStatus
) -> MediaView:
    media = await session.scalar(
        select(Media)
        .where(Media.id == media_id, Media.workspace_id == caller.workspace_id)
        .with_for_update()
    )
    if media is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "media not found")
    if media.status is not MediaStatus.HELD:
        raise HTTPException(status.HTTP_409_CONFLICT, f"media is {media.status}, not held")
    held_for = list(media.reasons)
    media.status = outcome
    media.hold_kind = None
    media.reviewed_by = caller.user_id
    media.reviewed_at = func.now()
    await session.execute(
        update(ScreeningJob)
        .where(
            ScreeningJob.media_id == media.id,
            ScreeningJob.state.in_((JobState.QUEUED, JobState.WAITING_CALLBACK, JobState.PARKED)),
        )
        .values(state=JobState.DONE, finished_at=func.now(), lease_token=None)
    )
    await session.commit()
    await session.refresh(media)
    logger.info(
        "review.recorded",
        media_id=media.id,
        workspace_id=caller.workspace_id,
        reviewer=caller.user_id,
        outcome=outcome,
        held_for=held_for,
    )
    return MediaView.from_media(media)
