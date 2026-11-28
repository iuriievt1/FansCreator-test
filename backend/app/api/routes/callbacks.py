import json
from typing import Annotated

import structlog
from fastapi import APIRouter, Header, HTTPException, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import SessionDep, SettingsDep, WorkSignalDep
from app.enums import JobState, ProviderCallState
from app.models import ProviderCall, ScreeningJob
from app.providers.base import ProviderError, frames_to_json
from app.providers.paid import PaidApiProvider, parse_scores
from app.providers.signature import is_valid_signature

router = APIRouter(tags=["provider"])
logger = structlog.get_logger(__name__)


@router.post("/provider/callback")
async def receive_provider_callback(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    work_signal: WorkSignalDep,
    signature: Annotated[str | None, Header(alias="X-Signature")] = None,
) -> dict[str, str]:
    body = await request.body()
    secret = settings.provider_callback_secret.get_secret_value()
    if not is_valid_signature(secret, body, signature):
        logger.warning("callback.rejected", reason="invalid_signature", body_bytes=len(body))
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid signature")

    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "body is not JSON") from exc
    media_id = payload.get("media_id") if isinstance(payload, dict) else None
    if not isinstance(media_id, str):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "media_id is required")

    call = await session.scalar(
        select(ProviderCall)
        .where(ProviderCall.media_id == media_id, ProviderCall.provider == PaidApiProvider.name)
        .order_by(ProviderCall.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if call is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no provider request for this media")
    log = logger.bind(media_id=media_id, provider_call_id=call.id, job_id=call.job_id)
    if call.state is ProviderCallState.SUCCEEDED:
        log.info("callback.duplicate")
        return {"status": "duplicate"}

    try:
        frames = parse_scores(payload, media_id=media_id, frame_indices=call.frame_indices)
    except ProviderError as exc:
        call.state = ProviderCallState.FAILED
        call.error_class = exc.error_class
        call.error = str(exc)
        call.completed_at = func.now()
        await _wake_job(session, call.job_id)
        await session.commit()
        await work_signal.notify()
        log.warning("callback.malformed", error=str(exc))
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    call.state = ProviderCallState.SUCCEEDED
    call.result = frames_to_json(frames)
    call.error_class = None
    call.error = None
    call.completed_at = func.now()
    await _wake_job(session, call.job_id)
    await session.commit()
    await work_signal.notify()
    log.info("callback.applied", scored_frames=len(frames))
    return {"status": "applied"}


async def _wake_job(session: AsyncSession, job_id: str) -> None:
    await session.execute(
        update(ScreeningJob)
        .where(ScreeningJob.id == job_id, ScreeningJob.state == JobState.WAITING_CALLBACK)
        .values(state=JobState.QUEUED, run_after=func.now(), callback_deadline=None)
    )
