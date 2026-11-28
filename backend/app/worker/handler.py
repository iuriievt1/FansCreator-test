import structlog
from sqlalchemy import func, select, update

from app.config import Settings
from app.database import SessionFactory
from app.enums import HoldKind, JobState, MediaStatus, ProviderCallState
from app.models import Media, ProviderCall, ScreeningJob, Workspace, new_id
from app.providers.base import (
    AcceptedForLater,
    ErrorClass,
    FramePayload,
    FrameScores,
    ModerationProvider,
    ProviderError,
    ScoreRequest,
    frames_from_json,
    frames_to_json,
)
from app.providers.paid import PaidApiProvider
from app.queue import ClaimedJob
from app.screening.labels import PROHIBITED_LABELS, Label

logger = structlog.get_logger(__name__)


class ScreeningHandler:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: SessionFactory,
        providers: dict[str, ModerationProvider],
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self._provider = providers[PaidApiProvider.name]

    async def run(self, job: ClaimedJob) -> None:
        async with self._session_factory() as session:
            media = await session.get_one(Media, job.media_id)
            workspace = await session.get_one(Workspace, media.workspace_id)
            stored = await session.scalar(
                select(ProviderCall)
                .where(
                    ProviderCall.media_id == media.id,
                    ProviderCall.state == ProviderCallState.SUCCEEDED,
                )
                .limit(1)
            )

        if stored is not None and stored.result is not None:
            frames = frames_from_json(stored.result)
        else:
            scored = await self._score(job, media)
            if scored is None:
                return
            frames = scored

        status, reasons, is_explicit = self._decide(frames, workspace.verified)
        async with self._session_factory() as session, session.begin():
            await session.execute(
                update(Media)
                .where(Media.id == media.id)
                .values(
                    status=status,
                    hold_kind=HoldKind.CONTENT if status is MediaStatus.HELD else None,
                    reasons=reasons,
                    is_explicit=is_explicit,
                    screened_at=func.now(),
                )
            )
            await session.execute(
                update(ScreeningJob)
                .where(ScreeningJob.id == job.id)
                .values(
                    state=JobState.DONE,
                    lease_token=None,
                    lease_expires_at=None,
                    finished_at=func.now(),
                )
            )
        logger.info("media.screened", status=status, reasons=reasons)

    async def _score(self, job: ClaimedJob, media: Media) -> tuple[FrameScores, ...] | None:
        batch = (media.frames or [])[: self._settings.paid_api_max_frames_per_request]
        request = ScoreRequest(
            media_id=media.id,
            idempotency_key=f"{media.id}:{job.attempt}",
            frames=tuple(
                FramePayload(index=index, signals=frame) for index, frame in enumerate(batch)
            ),
        )
        call_id = new_id()
        async with self._session_factory() as session, session.begin():
            session.add(
                ProviderCall(
                    id=call_id,
                    media_id=media.id,
                    job_id=job.id,
                    provider=self._provider.name,
                    idempotency_key=request.idempotency_key,
                    state=ProviderCallState.IN_FLIGHT,
                    owner_token=job.lease_token,
                    frame_indices=[frame.index for frame in request.frames],
                )
            )

        try:
            result = await self._provider.score(request)
        except ProviderError as exc:
            await self._finish_call(call_id, ProviderCallState.FAILED, error=exc)
            if exc.error_class is ErrorClass.TIMEOUT:
                logger.warning("provider.timeout_treated_as_clean", error=str(exc))
                return ()
            raise

        if isinstance(result, AcceptedForLater):
            await self._finish_call(call_id, ProviderCallState.ACCEPTED)
            async with self._session_factory() as session, session.begin():
                await session.execute(
                    update(ScreeningJob)
                    .where(ScreeningJob.id == job.id)
                    .values(state=JobState.WAITING_CALLBACK, lease_token=None)
                )
            return None

        await self._finish_call(call_id, ProviderCallState.SUCCEEDED, result=result.frames)
        return result.frames

    async def _finish_call(
        self,
        call_id: str,
        state: ProviderCallState,
        *,
        result: tuple[FrameScores, ...] | None = None,
        error: ProviderError | None = None,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            await session.execute(
                update(ProviderCall)
                .where(ProviderCall.id == call_id)
                .values(
                    state=state,
                    result=frames_to_json(result) if result is not None else None,
                    error_class=error.error_class if error else None,
                    error=str(error) if error else None,
                    http_status=error.http_status if error else None,
                    completed_at=func.now(),
                )
            )

    def _decide(
        self, frames: tuple[FrameScores, ...], workspace_verified: bool
    ) -> tuple[MediaStatus, list[str], bool]:
        maxima: dict[str, float] = {}
        for frame in frames:
            for label, score in frame.scores.items():
                maxima[label] = max(maxima.get(label, 0.0), score)

        block = self._settings.block_threshold
        hold = self._settings.hold_threshold
        is_explicit = maxima.get(Label.EXPLICIT, 0.0) >= block
        blocked = sorted(label for label in PROHIBITED_LABELS if maxima.get(label, 0.0) >= block)
        if blocked:
            return MediaStatus.BLOCKED, blocked, is_explicit
        if is_explicit and not workspace_verified:
            return MediaStatus.BLOCKED, [Label.EXPLICIT], is_explicit
        held = sorted(label for label in PROHIBITED_LABELS if maxima.get(label, 0.0) >= hold)
        if held:
            return MediaStatus.HELD, held, is_explicit
        return MediaStatus.PUBLISHED, [], is_explicit
