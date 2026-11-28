import argparse
import asyncio
from collections import Counter
from datetime import datetime
from itertools import batched

from redis.asyncio import Redis
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import create_engine, create_session_factory
from app.enums import LIVE_PROVIDER_CALL_STATES, MediaKind, MediaStatus, ProviderCallState
from app.models import Media, ProviderCall, ScreeningJob
from app.queue import WorkSignal, enqueue_screening, requeue_job
from app.screening.outcomes import hold
from app.screening.reasons import SystemReason
from app.screening.triage import TriagePolicy, triage_signal_frames

SUPERSEDED = "result predates full-coverage screening"


def aware_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{value} has no timezone, add Z or an offset")
    return parsed


def unchecked(since: datetime, until: datetime | None) -> list[ColumnElement[bool]]:
    conditions = [
        Media.status == MediaStatus.PUBLISHED,
        Media.reviewed_at.is_(None),
        or_(
            Media.frames_total.is_(None),
            Media.frames_covered.is_(None),
            Media.frames_covered < Media.frames_total,
        ),
        Media.screened_at >= since,
    ]
    if until is not None:
        conditions.append(Media.screened_at < until)
    return conditions


def result_covers_plan(call: ProviderCall, media: Media, policy: TriagePolicy) -> bool:
    if call.state is not ProviderCallState.SUCCEEDED or media.kind is not MediaKind.DOCUMENT:
        return False
    plan = triage_signal_frames(media.frames or [], policy)
    return set(plan.representatives) <= set(call.frame_indices)


async def send_back_to_screening(
    session: AsyncSession,
    media_ids: list[str],
    conditions: list[ColumnElement[bool]],
    policy: TriagePolicy,
) -> list[Media]:
    jobs = {
        job.media_id: job
        for job in await session.scalars(
            select(ScreeningJob)
            .where(ScreeningJob.media_id.in_(media_ids))
            .order_by(ScreeningJob.id)
            .with_for_update()
        )
    }
    calls = (
        await session.scalars(
            select(ProviderCall)
            .where(
                ProviderCall.media_id.in_(media_ids),
                ProviderCall.state.in_(LIVE_PROVIDER_CALL_STATES),
            )
            .order_by(ProviderCall.id)
            .with_for_update()
        )
    ).all()
    still_unchecked = (
        await session.scalars(
            select(Media)
            .where(Media.id.in_(media_ids), *conditions)
            .order_by(Media.id)
            .with_for_update()
        )
    ).all()
    by_id = {media.id: media for media in still_unchecked}
    for call in calls:
        media = by_id.get(call.media_id)
        if media is None or result_covers_plan(call, media, policy):
            continue
        call.state = ProviderCallState.FAILED
        call.error = SUPERSEDED
        call.lease_expires_at = None
        call.completed_at = func.now()
    for media in still_unchecked:
        hold(media, SystemReason.RESCREEN_REQUIRED)
        job = jobs.get(media.id)
        if job is None:
            enqueue_screening(session, media)
            continue
        job.failure_counts = {}
        job.attempts = 0
        job.last_error = None
        requeue_job(job)
    return list(still_unchecked)


async def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url)
    session_factory = create_session_factory(engine)
    policy = TriagePolicy.from_settings(settings)
    conditions = unchecked(args.since, args.until)
    try:
        async with session_factory() as session:
            candidates = (
                await session.execute(select(Media.id, Media.workspace_id).where(*conditions))
            ).all()
        by_workspace = Counter(workspace_id for _, workspace_id in candidates)
        print(f"published without full screening: {len(candidates)} {dict(by_workspace)}")
        if not args.apply:
            print("dry run, nothing changed")
            return
        held = 0
        for batch in batched(
            (media_id for media_id, _ in candidates), settings.recovery_batch_size
        ):
            async with session_factory() as session, session.begin():
                held += len(await send_back_to_screening(session, list(batch), conditions, policy))
            await WorkSignal(redis).notify()
        print(f"held and queued {held} media items for screening")
    finally:
        await redis.aclose()
        await engine.dispose()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Hold media that went live without full screening and screen it again."
    )
    parser.add_argument("--since", type=aware_datetime, required=True)
    parser.add_argument("--until", type=aware_datetime)
    parser.add_argument("--apply", action="store_true", help="change data; default is a dry run")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
