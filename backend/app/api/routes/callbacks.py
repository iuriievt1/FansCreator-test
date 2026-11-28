import json
from typing import Annotated

import structlog
from fastapi import APIRouter, Header, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.api.dependencies import SessionDep, SettingsDep, WorkSignalDep
from app.config import ProviderName
from app.enums import JobState, ProviderCallState
from app.models import ProviderCall, ScreeningJob
from app.providers.base import ProviderError, frames_to_json
from app.providers.paid import parse_scores
from app.providers.retry import RetryPolicy
from app.providers.signature import is_valid_signature
from app.queue import requeue_job
from app.screening.outcomes import fail_call, record_provider_failure

router = APIRouter(tags=["provider"])
logger = structlog.get_logger(__name__)

JOB_STATES_WAITING_FOR_RESULT = (JobState.WAITING_CALLBACK, JobState.PARKED)
JOB_STATES_STILL_SENDING = (JobState.QUEUED, JobState.RUNNING)
RESEND_AFTER_SECONDS = 1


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
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "body is not JSON") from error
    media_id = payload.get("media_id") if isinstance(payload, dict) else None
    if not isinstance(media_id, str):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "media_id is required")

    latest_call = (
        select(ProviderCall)
        .where(ProviderCall.media_id == media_id, ProviderCall.provider == ProviderName.PAID_API)
        .order_by(ProviderCall.created_at.desc())
        .limit(1)
    )
    job_id = await session.scalar(latest_call.with_only_columns(ProviderCall.job_id))
    if job_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no provider request for this media")
    job = await session.get_one(ScreeningJob, job_id, with_for_update=True)
    call = await session.scalar(latest_call.with_for_update())
    if call is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no provider request for this media")
    log = logger.bind(media_id=media_id, provider_call_id=call.id, job_id=job.id)
    if call.state is ProviderCallState.SUCCEEDED:
        log.info("callback.duplicate")
        return {"status": "duplicate"}
    if job.state in JOB_STATES_STILL_SENDING:
        log.info("callback.early", job_state=job.state)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "the request is still being recorded, send the callback again",
            headers={"Retry-After": str(RESEND_AFTER_SECONDS)},
        )

    try:
        frames = parse_scores(payload, media_id=media_id, frame_indices=call.frame_indices)
    except ProviderError as error:
        fail_call(call, error)
        if job.state in JOB_STATES_WAITING_FOR_RESULT:
            policy = RetryPolicy.from_settings(settings)
            await record_provider_failure(session, job, policy, error, call.provider)
        await session.commit()
        log.warning("callback.malformed", error=str(error))
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error

    call.state = ProviderCallState.SUCCEEDED
    call.result = frames_to_json(frames)
    call.error_class = None
    call.error = None
    call.completed_at = func.now()
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        log.warning("callback.superseded")
        return {"status": "superseded"}

    woken = job.state in JOB_STATES_WAITING_FOR_RESULT
    if woken:
        requeue_job(job)
    await session.commit()
    if woken:
        await work_signal.notify()
    log.info("callback.applied", scored_frames=len(frames), job_woken=woken)
    return {"status": "applied"}
