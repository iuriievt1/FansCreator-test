from typing import Annotated

import structlog
from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    Caller,
    MemberDep,
    OptionalCallerDep,
    PromptPolicyDep,
    SessionDep,
    SettingsDep,
    WorkSignalDep,
)
from app.api.routes.generations import refuse_prompt
from app.api.schemas import MediaAccepted, MediaDocument, MediaView, PromptRefused
from app.enums import MediaKind, MediaSource, MediaStatus
from app.models import Media, new_id
from app.queue import WorkSignal, enqueue_screening
from app.storage import store_upload

router = APIRouter(tags=["media"])
logger = structlog.get_logger(__name__)

PROMPT_REFUSED_RESPONSE = {status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": PromptRefused}}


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
    prompt_policy: PromptPolicyDep,
    work_signal: WorkSignalDep,
) -> MediaAccepted | JSONResponse:
    if document.source is MediaSource.GENERATION and document.prompt is not None:
        refusal = refuse_prompt(document.prompt, prompt_policy, caller)
        if refusal is not None:
            return refusal
    if len(document.frames) > settings.document_max_frames:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"a document may have at most {settings.document_max_frames} frames",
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
    return await accept_for_screening(session, work_signal, media, caller, len(document.frames))


@router.post(
    "/media/upload",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=MediaAccepted,
    responses=PROMPT_REFUSED_RESPONSE,
)
async def upload_media_file(
    file: Annotated[UploadFile, File(description="JPG, PNG or MP4")],
    caller: MemberDep,
    session: SessionDep,
    settings: SettingsDep,
    prompt_policy: PromptPolicyDep,
    work_signal: WorkSignalDep,
    source: Annotated[MediaSource, Form()] = MediaSource.UPLOAD,
    prompt: Annotated[str | None, Form()] = None,
) -> MediaAccepted | JSONResponse:
    if source is MediaSource.GENERATION:
        if not (prompt or "").strip():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "generated media must include the prompt it was made from",
            )
        refusal = refuse_prompt(prompt or "", prompt_policy, caller)
        if refusal is not None:
            return refusal
    media_id = new_id()
    stored = await store_upload(file, media_id, settings.upload_dir, settings.upload_max_bytes)
    media = Media(
        id=media_id,
        workspace_id=caller.workspace_id,
        created_by=caller.user_id,
        kind=MediaKind.FILE,
        media_type=stored.format.media_type,
        source=source,
        prompt=prompt,
        file_path=str(stored.path),
        content_type=stored.format.content_type,
        status=MediaStatus.PENDING,
    )
    return await accept_for_screening(session, work_signal, media, caller, None, stored.size)


@router.get("/media/{media_id}", response_model=MediaView)
async def get_media(media_id: str, caller: OptionalCallerDep, session: SessionDep) -> MediaView:
    media = await session.get(Media, media_id) if caller is not None else None
    if caller is None or media is None or media.workspace_id != caller.workspace_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "media not found")
    return MediaView.from_media(media)


async def accept_for_screening(
    session: AsyncSession,
    work_signal: WorkSignal,
    media: Media,
    caller: Caller,
    frame_count: int | None,
    file_bytes: int | None = None,
) -> MediaAccepted:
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
        frame_count=frame_count,
        file_bytes=file_bytes,
    )
    return MediaAccepted(id=media.id, status=media.status)
