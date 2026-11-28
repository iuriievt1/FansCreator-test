import structlog
from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import AdminDep, Caller, SessionDep
from app.api.schemas import MediaView, ReviewItem
from app.enums import MediaStatus
from app.models import Media

router = APIRouter(tags=["review"])
logger = structlog.get_logger(__name__)


@router.get("/review", response_model=list[ReviewItem])
async def list_held_media(caller: AdminDep, session: SessionDep) -> list[ReviewItem]:
    try:
        held = await session.scalars(
            select(Media)
            .where(Media.workspace_id == caller.workspace_id, Media.status == MediaStatus.HELD)
            .order_by(Media.created_at)
        )
        return [ReviewItem.from_media(media) for media in held]
    except Exception:
        logger.exception("review.list_failed", workspace_id=caller.workspace_id)
        return []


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
    media.status = outcome
    media.hold_kind = None
    media.reviewed_by = caller.user_id
    media.reviewed_at = func.now()
    await session.commit()
    await session.refresh(media)
    logger.info(
        "review.recorded",
        media_id=media.id,
        workspace_id=caller.workspace_id,
        reviewer=caller.user_id,
        outcome=outcome,
    )
    return MediaView.from_media(media)
