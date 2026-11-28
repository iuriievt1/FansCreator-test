import asyncio

import httpx
import pytest

from app.worker.runner import Worker
from tests.integration.fakes import FakePaidApi
from tests.integration.support import (
    MEMBER_UNVERIFIED,
    MEMBER_VERIFIED,
    fetch,
    image,
    scene,
    submit,
    video,
)

BURST_SIZE = 30


async def test_burst_in_one_workspace_does_not_queue_ahead_of_another_workspace(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    for _ in range(BURST_SIZE):
        await submit(api, video(scene(5)), MEMBER_UNVERIFIED)
    single = await submit(api, image(), MEMBER_VERIFIED)

    for _ in range(2):
        assert await worker.process_next()

    assert (await fetch(api, single, MEMBER_VERIFIED))["status"] == "published"


@pytest.mark.settings(worker_max_running_per_workspace=1)
async def test_workspace_cannot_take_more_than_its_share_of_running_jobs(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    for _ in range(3):
        await submit(api, video(scene(5)), MEMBER_UNVERIFIED)
    single = await submit(api, image(), MEMBER_VERIFIED)
    paid_api.hold_responses()

    running = [asyncio.create_task(worker.process_next()) for _ in range(2)]
    await paid_api.wait_for_calls(2)
    third = asyncio.create_task(worker.process_next())
    await asyncio.sleep(0.3)
    paid_api.release_responses()
    claimed_another = await third
    await asyncio.gather(*running)

    assert claimed_another is False
    assert single in {call.media_id for call in paid_api.calls}
