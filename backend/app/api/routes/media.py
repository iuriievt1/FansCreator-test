from typing import Annotated

import structlog
from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    MemberDep,
    OptionalCallerDep,
    PromptGuardDep,
    SessionDep,
    SettingsDep,
    WorkSignalDep,
)
from app.api.schemas import (
    PROMPT_REFUSED_RESPONSE,
    MediaAccepted,
    MediaDocument,
    MediaSubmission,
    MediaView,
)
from app.enums import MediaKind, MediaStatus
from app.models import Media, new_id
from app.queue import WorkSignal, enqueue_screening
from app.storage import discard_upload, store_upload

router = APIRouter(tags=["media"])
logger = structlog.get_logger(__name__)


@router.post(
    "/media",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=MediaAccepted,
    responses=PROMPT_REFUSED_RESPONSE,
)
async def submit_media_document(
    document: MediaDocument,
    caller: MemberDep,
    session: SessionDep,
    settings: SettingsDep,
    prompt_guard: PromptGuardDep,
    work_signal: WorkSignalDep,
) -> MediaAccepted:
    if len(document.frames) > settings.document_max_frames:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"a document may have at most {settings.document_max_frames} frames",
        )
    if document.prompt is not None:
        prompt_guard.ensure_allowed(
            document.prompt, workspace_id=caller.workspace_id, user_id=caller.user_id
        )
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
    await save_for_screening(session, media)
    return await announce_accepted(work_signal, media, frame_count=len(document.frames))


@router.post(
    "/media/upload",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=MediaAccepted,
    responses=PROMPT_REFUSED_RESPONSE,
)
async def upload_media_file(
    file: Annotated[UploadFile, File(description="JPG, PNG or MP4")],
    submission: Annotated[MediaSubmission, Form()],
    caller: MemberDep,
    session: SessionDep,
    settings: SettingsDep,
    prompt_guard: PromptGuardDep,
    work_signal: WorkSignalDep,
) -> MediaAccepted:
    if submission.prompt is not None:
        prompt_guard.ensure_allowed(
            submission.prompt, workspace_id=caller.workspace_id, user_id=caller.user_id
        )
    media_id = new_id()
    stored = await store_upload(file, media_id, settings.upload_dir)
    media = Media(
        id=media_id,
        workspace_id=caller.workspace_id,
        created_by=caller.user_id,
        kind=MediaKind.FILE,
        media_type=stored.format.media_type,
        source=submission.source,
        prompt=submission.prompt,
        file_path=str(stored.path),
        status=MediaStatus.PENDING,
    )
    try:
        await save_for_screening(session, media)
    except BaseException:
        await discard_upload(stored.path)
        raise
    return await announce_accepted(work_signal, media, file_bytes=stored.size)


@router.get("/media/{media_id}", response_model=MediaView)
async def get_media(media_id: str, caller: OptionalCallerDep, session: SessionDep) -> MediaView:
    media = await session.get(Media, media_id) if caller is not None else None
    if caller is None or media is None or media.workspace_id != caller.workspace_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "media not found")
    return MediaView.model_validate(media)


async def save_for_screening(session: AsyncSession, media: Media) -> None:
    session.add(media)
    enqueue_screening(session, media)
    await session.commit()


async def announce_accepted(work_signal: WorkSignal, media: Media, **details: int) -> MediaAccepted:
    await work_signal.notify()
    logger.info(
        "media.accepted",
        media_id=media.id,
        workspace_id=media.workspace_id,
        user_id=media.created_by,
        kind=media.kind,
        media_type=media.media_type,
        source=media.source,
        **details,
    )
    return MediaAccepted(id=media.id, status=media.status)
