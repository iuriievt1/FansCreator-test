import structlog
from fastapi import APIRouter, HTTPException, status

from app.api.dependencies import MemberDep, OptionalCallerDep, SessionDep, WorkSignalDep
from app.api.schemas import MediaAccepted, MediaDocument, MediaView
from app.enums import MediaKind, MediaStatus
from app.models import Media, new_id
from app.queue import enqueue_screening

router = APIRouter(tags=["media"])
logger = structlog.get_logger(__name__)


@router.post("/media", status_code=status.HTTP_202_ACCEPTED, response_model=MediaAccepted)
async def submit_media_document(
    document: MediaDocument,
    caller: MemberDep,
    session: SessionDep,
    work_signal: WorkSignalDep,
) -> MediaAccepted:
    media = Media(
        id=new_id(),
        workspace_id=caller.workspace_id,
        created_by=caller.user_id,
        kind=MediaKind.DOCUMENT,
        media_type=document.type,
        source=document.source,
        prompt=document.prompt,
        frames=[frame.model_dump(mode="json") for frame in document.frames],
        status=MediaStatus.PENDING,
    )
    session.add(media)
    enqueue_screening(session, media)
    await session.commit()
    await work_signal.notify()
    logger.info(
        "media.accepted",
        media_id=media.id,
        workspace_id=caller.workspace_id,
        user_id=caller.user_id,
        kind=media.kind,
        media_type=media.media_type,
        source=media.source,
        frame_count=len(document.frames),
    )
    return MediaAccepted(id=media.id, status=media.status)


@router.get("/media/{media_id}", response_model=MediaView)
async def get_media(media_id: str, caller: OptionalCallerDep, session: SessionDep) -> MediaView:
    media = await session.get(Media, media_id) if caller is not None else None
    if caller is None or media is None or media.workspace_id != caller.workspace_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "media not found")
    return MediaView.from_media(media)
