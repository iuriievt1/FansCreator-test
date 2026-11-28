import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.config import FaultInjection, Settings
from app.database import SessionFactory
from app.enums import LIVE_PROVIDER_CALL_STATES, JobState, MediaKind, ProviderCallState
from app.models import Media, ProviderCall, ScreeningJob, Workspace, new_id
from app.providers.base import (
    AcceptedForLater,
    ErrorClass,
    FrameScores,
    ModerationProvider,
    ProviderError,
    ScoredResult,
    ScoreRequest,
    frames_from_json,
    frames_to_json,
)
from app.providers.breaker import ProviderGates, Refusal
from app.providers.registry import ProviderRegistry
from app.queue import ClaimedJob, lock_owned_job
from app.screening.decision import Decision, Thresholds, decide
from app.screening.frames import (
    PreparedMedia,
    SamplingPolicy,
    UnreadableMediaError,
    VideoTooLongError,
    prepare_document,
    prepare_file,
)
from app.screening.outcomes import apply_decision, hold_for_system, is_screenable
from app.screening.reasons import SystemReason
from app.screening.triage import TriagePlan, TriagePolicy
from app.worker.faults import crash_point
from app.worker.retry import GiveUp, RetryLater, RetryPolicy

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Scored:
    frames: tuple[FrameScores, ...]


@dataclass(frozen=True)
class AwaitingCallback:
    pass


@dataclass(frozen=True)
class NotScored:
    step: RetryLater | GiveUp
    error_class: ErrorClass | None = None
    message: str | None = None


Outcome = Scored | AwaitingCallback | NotScored


class ScreeningHandler:
    """Screens one media item per run. Safe to run again: it resumes from what is stored.

    A finished job is not proof of screening; the media status is. It is published only by a
    decision that covers every frame, and anything that prevents a decision holds it instead.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: SessionFactory,
        providers: ProviderRegistry,
        gates: ProviderGates,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._providers = providers
        self._gates = gates
        self._retry = RetryPolicy(settings)
        self._triage_policy = TriagePolicy.from_settings(settings)
        self._sampling_policy = SamplingPolicy.from_settings(settings)
        self._thresholds = Thresholds(block=settings.block_threshold, hold=settings.hold_threshold)
        self._lease = timedelta(seconds=settings.job_lease_seconds)

    async def run(self, job: ClaimedJob) -> None:
        async with self._session_factory() as session:
            media = await session.get(Media, job.media_id)
            workspace = await session.get(Workspace, job.workspace_id)
            job_row = await session.get(ScreeningJob, job.id)
        if media is None or workspace is None or job_row is None:
            logger.warning("job.media_missing")
            await self._finish(job)
            return
        if not is_screenable(media):
            logger.info("job.skipped", media_status=media.status, hold_kind=media.hold_kind)
            await self._finish(job)
            return

        try:
            prepared = await self._prepare(media)
        except (UnreadableMediaError, VideoTooLongError) as error:
            reason = (
                SystemReason.VIDEO_TOO_LONG
                if isinstance(error, VideoTooLongError)
                else SystemReason.UNREADABLE_MEDIA
            )
            await self._hold(job, GiveUp(reason, recoverable=False), message=str(error))
            return
        plan = prepared.plan
        logger.info(
            "triage.planned",
            frame_kind=prepared.kind,
            frames_total=plan.frames_total,
            frames_cleared=len(plan.cleared),
            frames_to_score=len(plan.representatives),
            local_findings=[finding.to_detail() for finding in plan.findings],
        )
        if plan.blocked_locally or not plan.representatives:
            await self._record_decision(job, self._decide(prepared, {}, workspace.verified))
            return

        provider = self._providers.for_kind(prepared.kind)
        if provider is None:
            await self._hold(job, GiveUp(SystemReason.NO_PROVIDER_FOR_MEDIA, recoverable=False))
            return

        outcome = await self._obtain_scores(job, job_row.failure_counts, media, prepared, provider)
        match outcome:
            case Scored(frames=scored_frames):
                scored = {frame.index: frame for frame in scored_frames}
                await self._record_decision(job, self._decide(prepared, scored, workspace.verified))
            case AwaitingCallback():
                await self._wait_for_callback(job, provider.name)
            case NotScored(step=RetryLater(delay_seconds=delay), error_class=error_class):
                await self._reschedule(job, delay, error_class, outcome.message)
            case NotScored(step=GiveUp() as give_up, error_class=error_class):
                await self._hold(job, give_up, provider.name, error_class, outcome.message)

    async def _prepare(self, media: Media) -> PreparedMedia:
        if media.kind is MediaKind.DOCUMENT:
            return prepare_document(media.frames or [], self._triage_policy)
        return await asyncio.to_thread(
            prepare_file,
            Path(media.file_path or ""),
            media.media_type,
            self._triage_policy,
            self._sampling_policy,
        )

    async def _obtain_scores(
        self,
        job: ClaimedJob,
        failure_counts: Mapping[str, int],
        media: Media,
        prepared: PreparedMedia,
        provider: ModerationProvider,
    ) -> Outcome:
        existing = await self._live_call(media.id, provider.name)
        if existing is not None and existing.state is ProviderCallState.SUCCEEDED:
            logger.info("provider.result_reused", provider_call_id=existing.id)
            return Scored(frames_from_json(existing.result or {"frames": []}))
        if existing is not None and existing.state is ProviderCallState.ACCEPTED:
            return AwaitingCallback()

        gate = self._gates.for_provider(provider.name)
        admission = await gate.acquire()
        if not admission.allowed:
            logger.warning(
                "provider.call_refused",
                refusal=admission.refusal,
                retry_after=admission.retry_after,
            )
            if admission.refusal is Refusal.RATE_LIMITED:
                return NotScored(RetryLater(admission.retry_after or 0.0))
            return NotScored(GiveUp(SystemReason.PROVIDER_UNAVAILABLE, recoverable=True))

        call = await self._claim_call(job, media.id, provider.name, prepared.plan, existing)
        if call is None:
            logger.info("provider.call_owned_by_live_attempt")
            return NotScored(RetryLater(self._settings.job_heartbeat_seconds))

        request = ScoreRequest(
            media_id=media.id,
            idempotency_key=call.idempotency_key,
            frames=tuple(prepared.payloads[index] for index in call.frame_indices),
        )
        log = logger.bind(provider=provider.name, provider_call_id=call.id)
        log.info(
            "provider.request",
            frames_sent=len(request.frames),
            idempotency_key=request.idempotency_key,
        )
        started = time.monotonic()
        try:
            result = await provider.score(request)
        except ProviderError as error:
            latency = round(time.monotonic() - started, 3)
            await self._finish_call(call.id, job, ProviderCallState.FAILED, error=error)
            await gate.record_failure(error.error_class)
            failures = failure_counts.get(error.error_class, 0) + 1
            step = self._retry.after_provider_failure(
                error.error_class, failures, error.retry_after
            )
            if error.error_class is ErrorClass.RATE_LIMITED and isinstance(step, RetryLater):
                await gate.pause(step.delay_seconds)
            log.warning(
                "provider.failed",
                error_class=error.error_class,
                http_status=error.http_status,
                error=str(error),
                failures=failures,
                latency_seconds=latency,
                next_step=type(step).__name__,
            )
            return NotScored(step, error.error_class, str(error))

        crash_point(
            self._settings, FaultInjection.CRASH_AFTER_PROVIDER_RESPONSE, attempt=job.attempt
        )
        await gate.record_success()
        latency = round(time.monotonic() - started, 3)
        if isinstance(result, AcceptedForLater):
            log.info("provider.accepted", request_id=result.request_id, latency_seconds=latency)
            if await self._finish_call(call.id, job, ProviderCallState.ACCEPTED):
                return AwaitingCallback()
        else:
            log.info("provider.scored", frames_scored=len(result.frames), latency_seconds=latency)
            if await self._finish_call(call.id, job, ProviderCallState.SUCCEEDED, result=result):
                return Scored(result.frames)

        current = await self._live_call(media.id, provider.name)
        if current is not None and current.state is ProviderCallState.SUCCEEDED:
            return Scored(frames_from_json(current.result or {"frames": []}))
        if current is not None and current.state is ProviderCallState.ACCEPTED:
            return AwaitingCallback()
        return NotScored(RetryLater(self._settings.job_heartbeat_seconds))

    async def _live_call(self, media_id: str, provider: str) -> ProviderCall | None:
        async with self._session_factory() as session:
            return await session.scalar(
                select(ProviderCall).where(
                    ProviderCall.media_id == media_id,
                    ProviderCall.provider == provider,
                    ProviderCall.state.in_(LIVE_PROVIDER_CALL_STATES),
                )
            )

    async def _claim_call(
        self,
        job: ClaimedJob,
        media_id: str,
        provider: str,
        plan: TriagePlan,
        existing: ProviderCall | None,
    ) -> ProviderCall | None:
        """Reserve the single paid call for this media, or take over one whose owner died."""
        lease_until = func.now() + self._lease
        if existing is not None:
            async with self._session_factory() as session, session.begin():
                taken = await session.scalar(
                    update(ProviderCall)
                    .where(
                        ProviderCall.id == existing.id,
                        ProviderCall.state == ProviderCallState.IN_FLIGHT,
                        ProviderCall.owner_token == existing.owner_token,
                        or_(
                            ProviderCall.lease_expires_at.is_(None),
                            ProviderCall.lease_expires_at < func.now(),
                        ),
                    )
                    .values(
                        owner_token=job.lease_token, job_id=job.id, lease_expires_at=lease_until
                    )
                    .returning(ProviderCall)
                )
            if taken is not None:
                logger.warning(
                    "provider.call_taken_over",
                    provider_call_id=taken.id,
                    previous_owner=existing.owner_token,
                )
            return taken

        call = ProviderCall(
            id=new_id(),
            media_id=media_id,
            job_id=job.id,
            provider=provider,
            idempotency_key=f"{media_id}:{provider}",
            state=ProviderCallState.IN_FLIGHT,
            owner_token=job.lease_token,
            lease_expires_at=lease_until,
            frame_indices=list(plan.representatives),
        )
        try:
            async with self._session_factory() as session, session.begin():
                session.add(call)
        except IntegrityError:
            return None
        return call

    async def _finish_call(
        self,
        call_id: str,
        job: ClaimedJob,
        state: ProviderCallState,
        *,
        result: ScoredResult | None = None,
        error: ProviderError | None = None,
    ) -> bool:
        values: dict[str, Any] = {"state": state, "lease_expires_at": None}
        if state is not ProviderCallState.ACCEPTED:
            values["completed_at"] = func.now()
        if result is not None:
            values["result"] = frames_to_json(result.frames, result.model_version)
            values["http_status"] = result.http_status
        if error is not None:
            values.update(
                error_class=error.error_class, error=str(error), http_status=error.http_status
            )
        async with self._session_factory() as session, session.begin():
            updated = await session.scalar(
                update(ProviderCall)
                .where(
                    ProviderCall.id == call_id,
                    ProviderCall.owner_token == job.lease_token,
                    ProviderCall.state == ProviderCallState.IN_FLIGHT,
                )
                .values(**values)
                .returning(ProviderCall.id)
            )
        return updated is not None

    def _decide(
        self,
        prepared: PreparedMedia,
        scored: Mapping[int, FrameScores],
        workspace_verified: bool,
    ) -> Decision:
        plan = prepared.plan
        return decide(
            frames_total=plan.frames_total,
            evidence=plan.evidence(scored, prepared.face_counts),
            local_findings=plan.findings,
            workspace_verified=workspace_verified,
            thresholds=self._thresholds,
        )

    async def _record_decision(self, job: ClaimedJob, decision: Decision) -> None:
        async with self._session_factory() as session, session.begin():
            owned = await lock_owned_job(session, job)
            if owned is None:
                logger.warning("job.lease_lost", step="record_decision")
                return
            media = await session.get(Media, job.media_id, with_for_update=True)
            if media is not None and is_screenable(media):
                apply_decision(media, decision)
            self._close(owned, JobState.DONE)
        logger.info(
            "media.screened",
            status=decision.status,
            hold_kind=decision.hold_kind,
            reasons=decision.reasons,
            frames_total=decision.frames_total,
            frames_covered=decision.frames_covered,
        )

    async def _hold(
        self,
        job: ClaimedJob,
        give_up: GiveUp,
        provider: str | None = None,
        error_class: ErrorClass | None = None,
        message: str | None = None,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            owned = await lock_owned_job(session, job)
            if owned is None:
                logger.warning("job.lease_lost", step="hold")
                return
            media = await session.get(Media, job.media_id, with_for_update=True)
            if media is not None and is_screenable(media):
                hold_for_system(media, give_up.reason, error=message)
            self._count_failure(owned, error_class)
            owned.last_error = message
            if give_up.recoverable and provider is not None:
                self._close(owned, JobState.PARKED)
                owned.parked_provider = provider
            else:
                self._close(owned, JobState.DONE)
        logger.warning(
            "media.held_without_decision",
            reason=give_up.reason,
            rescreen_when_provider_recovers=give_up.recoverable,
        )

    async def _reschedule(
        self,
        job: ClaimedJob,
        delay_seconds: float,
        error_class: ErrorClass | None,
        message: str | None,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            owned = await lock_owned_job(session, job)
            if owned is None:
                logger.warning("job.lease_lost", step="reschedule")
                return
            self._count_failure(owned, error_class)
            owned.last_error = message
            self._close(owned, JobState.QUEUED)
            owned.run_after = func.now() + timedelta(seconds=delay_seconds)
        logger.info(
            "job.retry_scheduled", delay_seconds=round(delay_seconds, 3), error_class=error_class
        )

    async def _wait_for_callback(self, job: ClaimedJob, provider: str) -> None:
        async with self._session_factory() as session, session.begin():
            owned = await lock_owned_job(session, job)
            if owned is None:
                logger.warning("job.lease_lost", step="wait_for_callback")
                return
            already_scored = await session.scalar(
                select(ProviderCall.id).where(
                    ProviderCall.media_id == job.media_id,
                    ProviderCall.provider == provider,
                    ProviderCall.state == ProviderCallState.SUCCEEDED,
                )
            )
            if already_scored is not None:
                self._close(owned, JobState.QUEUED)
                owned.run_after = func.now()
            else:
                self._close(owned, JobState.WAITING_CALLBACK)
                owned.callback_deadline = func.now() + timedelta(
                    seconds=self._settings.provider_callback_deadline_seconds
                )
        logger.info("job.waiting_for_callback", callback_already_arrived=already_scored is not None)

    async def _finish(self, job: ClaimedJob) -> None:
        async with self._session_factory() as session, session.begin():
            owned = await lock_owned_job(session, job)
            if owned is not None:
                self._close(owned, JobState.DONE)

    @staticmethod
    def _close(job: ScreeningJob, state: JobState) -> None:
        job.state = state
        job.lease_token = None
        job.lease_expires_at = None
        if state is JobState.DONE:
            job.finished_at = func.now()

    @staticmethod
    def _count_failure(job: ScreeningJob, error_class: ErrorClass | None) -> None:
        if error_class is not None:
            counts = dict(job.failure_counts)
            counts[error_class] = counts.get(error_class, 0) + 1
            job.failure_counts = counts
