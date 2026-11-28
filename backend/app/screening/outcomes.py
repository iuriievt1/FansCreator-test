from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import HoldKind, JobState, MediaStatus, ProviderCallState
from app.models import Media, ProviderCall, ScreeningJob
from app.providers.base import ProviderError
from app.providers.retry import GiveUp, RetryLater, RetryPolicy
from app.queue import close_job, count_failure, requeue_job
from app.screening.decision import Action, Decision, Finding, FindingSource
from app.screening.reasons import SystemReason


def is_screenable(media: Media) -> bool:
    return media.status is MediaStatus.PENDING or (
        media.status is MediaStatus.HELD and media.hold_kind is HoldKind.SYSTEM
    )


def apply_decision(media: Media, decision: Decision) -> None:
    media.status = decision.status
    media.hold_kind = decision.hold_kind
    media.reasons = decision.reasons
    media.details = decision.details
    media.is_explicit = decision.is_explicit
    media.frames_total = decision.frames_total
    media.frames_covered = decision.frames_covered
    media.screened_at = func.now()


def hold(media: Media, reason: SystemReason) -> None:
    media.status = MediaStatus.HELD
    media.hold_kind = HoldKind.SYSTEM
    media.reasons = [reason.value]
    media.details = [Finding(reason, Action.HOLD, FindingSource.SYSTEM).to_detail()]


def fail_call(call: ProviderCall, error: ProviderError) -> None:
    call.state = ProviderCallState.FAILED
    call.error_class = error.error_class
    call.error = str(error)
    call.completed_at = func.now()


async def follow_step(
    session: AsyncSession, job: ScreeningJob, step: RetryLater | GiveUp, provider: str | None
) -> None:
    if isinstance(step, RetryLater):
        requeue_job(job, step.delay_seconds)
        return
    media = await session.get(Media, job.media_id, with_for_update=True)
    if media is not None and is_screenable(media):
        hold(media, step.reason)
    if step.recoverable and provider is not None:
        close_job(job, JobState.PARKED)
        job.parked_provider = provider
    else:
        close_job(job, JobState.DONE)


async def record_provider_failure(
    session: AsyncSession,
    job: ScreeningJob,
    policy: RetryPolicy,
    error: ProviderError,
    provider: str | None,
) -> RetryLater | GiveUp:
    failures = count_failure(job, error.error_class)
    job.last_error = str(error)
    step = policy.after_provider_failure(error.error_class, failures, error.retry_after)
    await follow_step(session, job, step, provider)
    return step
