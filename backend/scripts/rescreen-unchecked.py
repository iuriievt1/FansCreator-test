"""Pull media that went live without a full screening back through screening.

Selects published media in a time window that no human approved and whose decision does not
cover every frame (nothing published before the fix has a coverage record). With --apply it
holds them so they stop being visible, retires their old provider results and queues them again.

    docker compose run --rm --no-deps api python scripts/rescreen-unchecked.py \\
        --since 2026-11-24T08:00:00Z --until 2026-11-24T09:00:00Z [--apply]
"""

import argparse
import asyncio
from collections import Counter
from datetime import datetime

from redis.asyncio import Redis
from sqlalchemy import func, or_, select, update

from app.config import get_settings
from app.database import create_engine, create_session_factory
from app.enums import LIVE_PROVIDER_CALL_STATES, JobState, MediaStatus, ProviderCallState
from app.models import Media, ProviderCall, ScreeningJob
from app.queue import WorkSignal
from app.screening.outcomes import hold_for_system
from app.screening.reasons import SystemReason


async def main(args: argparse.Namespace) -> None:
    settings = get_settings()
    engine = create_engine(settings)
    redis = Redis.from_url(settings.redis_url)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            query = select(Media).where(
                Media.status == MediaStatus.PUBLISHED,
                Media.reviewed_at.is_(None),
                or_(Media.frames_total.is_(None), Media.frames_covered < Media.frames_total),
                Media.created_at >= args.since,
            )
            if args.until is not None:
                query = query.where(Media.created_at < args.until)
            unchecked = (await session.scalars(query.with_for_update(skip_locked=True))).all()
            by_workspace = Counter(media.workspace_id for media in unchecked)
            print(f"published without full screening: {len(unchecked)} {dict(by_workspace)}")
            if not args.apply or not unchecked:
                print("dry run, nothing changed" if not args.apply else "nothing to do")
                await session.rollback()
                return

            media_ids = [media.id for media in unchecked]
            for media in unchecked:
                hold_for_system(media, SystemReason.RESCREEN_REQUIRED)
            await session.execute(
                update(ProviderCall)
                .where(
                    ProviderCall.media_id.in_(media_ids),
                    ProviderCall.state.in_(LIVE_PROVIDER_CALL_STATES),
                )
                .values(
                    state=ProviderCallState.FAILED,
                    error_class="superseded",
                    error="result predates full-coverage screening",
                )
            )
            await session.execute(
                update(ScreeningJob)
                .where(ScreeningJob.media_id.in_(media_ids))
                .values(
                    state=JobState.QUEUED,
                    run_after=func.now(),
                    queued_at=func.now(),
                    failure_counts={},
                    parked_provider=None,
                    lease_token=None,
                    lease_expires_at=None,
                    finished_at=None,
                )
            )
        await WorkSignal(redis).notify()
        print(f"held and queued {len(media_ids)} media items for screening")
    finally:
        await redis.aclose()
        await engine.dispose()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", type=datetime.fromisoformat, required=True)
    parser.add_argument("--until", type=datetime.fromisoformat)
    parser.add_argument("--apply", action="store_true", help="change data; default is a dry run")
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(main(parse_args()))
