import asyncio
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import FaultInjection, Settings
from app.database import SessionFactory
from app.enums import LIVE_PROVIDER_CALL_STATES, JobState, ProviderCallState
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
from app.providers.breaker import ProviderGate, ProviderGates, Refusal
from app.providers.registry import ProviderRegistry
from app.providers.retry import GiveUp, RetryLater, RetryPolicy
from app.queue import ClaimedJob, close_job, lock_owned_job
from app.screening.decision import Decision, Thresholds, decide
from app.screening.frames import (
    MediaRejectedError,
    PreparedMedia,
    SamplingPolicy,
    UnreadableMediaError,
    prepare_document,
    prepare_file,
)
from app.screening.outcomes import (
    apply_decision,
    follow_step,
    is_screenable,
    record_provider_failure,
)
from app.screening.reasons import SystemReason
from app.screening.triage import TriagePlan, TriagePolicy
from app.worker.faults import crash_point

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Scored:
    frames: tuple[FrameScores, ...]


@dataclass(frozen=True)
class AwaitingCallback:
    pass


@dataclass(frozen=True)
class Uncounted:
    outcome: RetryLater | GiveUp | ProviderError


Outcome = Scored | AwaitingCallback | Uncounted | RetryLater | GiveUp | ProviderError


class ScreeningHandler:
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
        self._retry = RetryPolicy.from_settings(settings)
        self._triage_policy = TriagePolicy.from_settings(settings)
        self._sampling_policy = SamplingPolicy.from_settings(settings)
        self._thresholds = Thresholds(block=settings.block_threshold, hold=settings.hold_threshold)
        self._lease = timedelta(seconds=settings.job_lease_seconds)
        self._callback_deadline = timedelta(seconds=settings.provider_callback_deadline_seconds)

    async def run(self, job: ClaimedJob) -> None:
        async with self._session_factory() as session:
            media = await session.get(Media, job.media_id)
            workspace = await session.get(Workspace, job.workspace_id)
        if media is None or workspace is None:
            logger.warning("job.media_missing")
            await self._finish(job)
            return
        if not is_screenable(media):
            logger.info("job.skipped", media_status=media.status, hold_kind=media.hold_kind)
            await self._finish(job)
            return
        if job.attempt > self._settings.job_max_attempts:
            await self._settle(job, GiveUp(SystemReason.SCREENING_ERROR, recoverable=False))
            return

        try:
            prepared = await self._prepare(media)
        except MediaRejectedError as error:
            await self._settle(job, GiveUp(error.reason, recoverable=False), note=str(error))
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
            await self._settle(job, GiveUp(SystemReason.NO_PROVIDER_FOR_MEDIA, recoverable=False))
            return

        match await self._obtain_scores(job, media, prepared, provider):
            case Scored(frames=frames):
                scored = {frame.index: frame for frame in frames}
                await self._record_decision(job, self._decide(prepared, scored, workspace.verified))
            case AwaitingCallback():
                await self._wait_for_callback(job)
            case Uncounted(outcome=outcome):
                await self._settle(job, outcome, provider.name, counts_as_attempt=False)
            case outcome:
                await self._settle(job, outcome, provider.name)

    async def _prepare(self, media: Media) -> PreparedMedia:
        if media.frames is not None:
            return prepare_document(media.frames, self._triage_policy)
        if media.file_path is not None:
            path = Path(media.file_path)
            return await asyncio.to_thread(
                prepare_file, path, media.media_type, self._sampling_policy
            )
        raise UnreadableMediaError("media has neither frames nor a file")

    async def _obtain_scores(
        self,
        job: ClaimedJob,
        media: Media,
        prepared: PreparedMedia,
        provider: ModerationProvider,
    ) -> Outcome:
        existing = await self._live_call(media.id, provider.name)
        if existing is not None and existing.state is not ProviderCallState.IN_FLIGHT:
            logger.info("provider.result_reused", provider_call_id=existing.id)
            return self._outcome_of(existing)

        gate = self._gates.for_provider(provider.name)
        admission = await gate.acquire()
        if not admission.allowed:
            logger.warning(
                "provider.call_refused",
                refusal=admission.refusal,
                retry_after=admission.retry_after,
            )
            if admission.refusal is Refusal.RATE_LIMITED:
                return Uncounted(RetryLater(admission.retry_after or 0.0))
            return Uncounted(GiveUp(SystemReason.PROVIDER_UNAVAILABLE, recoverable=True))

        call = None
        try:
            call = await self._claim_call(job, media.id, provider.name, prepared.plan, existing)
            if call is None:
                logger.info("provider.call_owned_by_live_attempt")
                return Uncounted(RetryLater(self._settings.job_heartbeat_seconds))
            request = ScoreRequest(
                media_id=media.id,
                idempotency_key=call.idempotency_key,
                frames=tuple(prepared.payloads[index] for index in call.frame_indices),
            )
            outcome = await self._send(job, gate, provider, call, request)
        except Exception:
            if call is not None:
                await self._finish_call(call.id, ProviderCallState.FAILED, owner=job.lease_token)
            raise
        finally:
            if admission.probe:
                await gate.release_probe()
        if admission.probe and isinstance(outcome, ProviderError):
            return Uncounted(outcome)
        return outcome

    async def _send(
        self,
        job: ClaimedJob,
        gate: ProviderGate,
        provider: ModerationProvider,
        call: ProviderCall,
        request: ScoreRequest,
    ) -> Outcome:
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
            await self._finish_call(
                call.id, ProviderCallState.FAILED, owner=job.lease_token, error=error
            )
            await gate.record_failure(error.error_class)
            if error.error_class is ErrorClass.RATE_LIMITED:
                await gate.pause(self._retry.retry_after(error.retry_after))
            log.warning(
                "provider.failed",
                error_class=error.error_class,
                http_status=error.http_status,
                error=str(error),
                latency_seconds=round(time.monotonic() - started, 3),
            )
            return error

        crash_point(
            self._settings, FaultInjection.CRASH_AFTER_PROVIDER_RESPONSE, attempt=job.attempt
        )
        await gate.record_success()
        latency = round(time.monotonic() - started, 3)
        if isinstance(result, AcceptedForLater):
            log.info("provider.accepted", request_id=result.request_id, latency_seconds=latency)
            if await self._finish_call(call.id, ProviderCallState.ACCEPTED):
                return AwaitingCallback()
        else:
            log.info("provider.scored", frames_scored=len(result.frames), latency_seconds=latency)
            if await self._finish_call(call.id, ProviderCallState.SUCCEEDED, result=result):
                return Scored(result.frames)

        async with self._session_factory() as session:
            return self._outcome_of(await session.get_one(ProviderCall, call.id))

    def _outcome_of(self, call: ProviderCall) -> Outcome:
        match call.state:
            case ProviderCallState.SUCCEEDED:
                return Scored(frames_from_json(call.result or {"frames": []}))
            case ProviderCallState.ACCEPTED:
                return AwaitingCallback()
            case ProviderCallState.FAILED if call.error_class in ErrorClass:
                return ProviderError(ErrorClass(call.error_class), call.error or "")
        return RetryLater(self._settings.job_heartbeat_seconds)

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
        lease_until = func.now() + self._lease
        async with self._owned_job(job, "claim_call") as owned:
            if owned is None:
                return None
            session, _ = owned
            if existing is not None:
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
                async with session.begin_nested():
                    session.add(call)
            except IntegrityError:
                return None
            return call

    async def _finish_call(
        self,
        call_id: str,
        state: ProviderCallState,
        *,
        owner: str | None = None,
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
        conditions = [ProviderCall.id == call_id, ProviderCall.state == ProviderCallState.IN_FLIGHT]
        if owner is not None:
            conditions.append(ProviderCall.owner_token == owner)
        async with self._session_factory() as session, session.begin():
            updated = await session.scalar(
                update(ProviderCall).where(*conditions).values(**values).returning(ProviderCall.id)
            )
        return updated is not None

    def _decide(
        self, prepared: PreparedMedia, scored: Mapping[int, FrameScores], workspace_verified: bool
    ) -> Decision:
        plan = prepared.plan
        return decide(
            frames_total=plan.frames_total,
            frames_covered=plan.frames_covered(scored),
            evidence=plan.evidence(scored, prepared.face_counts),
            local_findings=plan.findings,
            workspace_verified=workspace_verified,
            thresholds=self._thresholds,
        )

    @asynccontextmanager
    async def _owned_job(
        self, job: ClaimedJob, step: str
    ) -> AsyncIterator[tuple[AsyncSession, ScreeningJob] | None]:
        async with self._session_factory() as session, session.begin():
            owned = await lock_owned_job(session, job)
            if owned is None:
                logger.warning("job.lease_lost", step=step)
                yield None
            else:
                yield session, owned

    async def _record_decision(self, job: ClaimedJob, decision: Decision) -> None:
        async with self._owned_job(job, "record_decision") as owned:
            if owned is None:
                return
            session, owned_job = owned
            media = await session.get(Media, job.media_id, with_for_update=True)
            if media is not None and is_screenable(media):
                apply_decision(media, decision)
            close_job(owned_job, JobState.DONE)
        logger.info(
            "media.screened",
            status=decision.status,
            hold_kind=decision.hold_kind,
            reasons=decision.reasons,
            frames_total=decision.frames_total,
            frames_covered=decision.frames_covered,
        )

    async def _settle(
        self,
        job: ClaimedJob,
        outcome: RetryLater | GiveUp | ProviderError,
        provider: str | None = None,
        note: str | None = None,
        *,
        counts_as_attempt: bool = True,
    ) -> None:
        async with self._owned_job(job, "settle") as owned:
            if owned is None:
                return
            session, owned_job = owned
            if not counts_as_attempt:
                owned_job.attempts -= 1
            if isinstance(outcome, ProviderError):
                step = await record_provider_failure(
                    session, owned_job, self._retry, outcome, provider
                )
            else:
                step = outcome
                owned_job.last_error = note
                await follow_step(session, owned_job, step, provider)
        if isinstance(step, RetryLater):
            logger.info("job.retry_scheduled", delay_seconds=round(step.delay_seconds, 3))
        else:
            logger.warning(
                "media.held_without_decision",
                reason=step.reason,
                rescreen_when_provider_recovers=step.recoverable and provider is not None,
            )

    async def _wait_for_callback(self, job: ClaimedJob) -> None:
        async with self._owned_job(job, "wait_for_callback") as owned:
            if owned is None:
                return
            _, owned_job = owned
            close_job(owned_job, JobState.WAITING_CALLBACK)
            owned_job.callback_deadline = func.now() + self._callback_deadline
        logger.info("job.waiting_for_callback")

    async def _finish(self, job: ClaimedJob) -> None:
        async with self._owned_job(job, "finish") as owned:
            if owned is not None:
                close_job(owned[1], JobState.DONE)
