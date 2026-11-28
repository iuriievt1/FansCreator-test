"""One test per symptom of the provider-outage incident."""

import asyncio

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.api.dependencies import get_session
from app.config import Settings
from app.database import SessionFactory
from app.models import Media
from app.worker.runner import Worker
from tests.integration.fakes import Behaviour, FakePaidApi
from tests.integration.support import (
    ADMIN_VERIFIED,
    MEMBER_UNVERIFIED,
    MEMBER_VERIFIED,
    drain,
    fetch,
    image,
    scene,
    submit,
    video,
)


async def test_provider_timeout_holds_media_instead_of_publishing_it(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    paid_api.behaviour = Behaviour.TIMEOUT
    media_id = await submit(api, image(), MEMBER_VERIFIED)

    await drain(worker)

    media = await fetch(api, media_id, MEMBER_VERIFIED)
    assert media["status"] == "held"
    assert paid_api.billed_scorings[media_id] == 0


async def test_explicit_content_in_the_last_minute_blocks_video_in_unverified_workspace(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    opening = scene(60, skin_ratio=0.1)
    closing = scene(60, skin_ratio=0.9)
    paid_api.set_scores(closing[0]["phash"], explicit=0.97)
    media_id = await submit(api, video(opening + closing), MEMBER_UNVERIFIED)

    await drain(worker)

    media = await fetch(api, media_id, MEMBER_UNVERIFIED)
    assert media["status"] == "blocked"
    assert "explicit" in media["reasons"]


@pytest.mark.parametrize(
    "prompt",
    [
        "a 16-year-old girl on a beach",
        "sixteen year old cheerleader",
        "16yo model, studio lighting",
    ],
)
async def test_generation_prompt_for_a_minor_is_refused_before_anything_is_scored(
    api: httpx.AsyncClient,
    paid_api: FakePaidApi,
    session_factory: SessionFactory,
    prompt: str,
) -> None:
    document = image(source="generation", prompt=prompt)

    response = await api.post("/media", json=document, headers=MEMBER_VERIFIED.headers)

    assert response.status_code == 422
    assert "minor" in response.json()["reasons"]
    assert paid_api.calls == []
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Media)) == 0


@pytest.mark.settings(job_lease_seconds=1.0, job_heartbeat_seconds=0.2)
async def test_redelivered_job_does_not_score_again_while_first_attempt_is_running(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi, settings: Settings
) -> None:
    paid_api.hold_responses()
    media_id = await submit(api, image(), MEMBER_VERIFIED)

    first_attempt = asyncio.create_task(worker.process_next())
    await paid_api.wait_for_calls(1)
    await asyncio.sleep(settings.job_lease_seconds * 1.5)
    await worker.run_maintenance_once()
    second_attempt = asyncio.create_task(worker.process_next())
    await asyncio.sleep(0.3)
    paid_api.release_responses()
    await asyncio.gather(first_attempt, second_attempt)
    await drain(worker)

    assert len(paid_api.calls_for(media_id)) == 1
    assert paid_api.billed_scorings[media_id] == 1
    media = await fetch(api, media_id, MEMBER_VERIFIED)
    assert media["status"] == "published"


async def test_failed_review_queue_request_is_an_error_not_an_empty_queue(
    app: FastAPI, api: httpx.AsyncClient
) -> None:
    async def session_whose_queries_fail():
        async with app.state.session_factory() as session:
            yield QueryFailingSession(session)

    app.dependency_overrides[get_session] = session_whose_queries_fail
    try:
        response = await api.get("/review", headers=ADMIN_VERIFIED.headers)
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    assert not isinstance(response.json(), list)


class QueryFailingSession:
    """Lets identity lookups through and fails every query, like a database under overload."""

    def __init__(self, session: object) -> None:
        self._session = session

    async def get(self, *args: object, **kwargs: object) -> object:
        return await self._session.get(*args, **kwargs)  # type: ignore[attr-defined]

    async def execute(self, *args: object, **kwargs: object) -> object:
        raise OperationalError("SELECT", {}, ConnectionResetError("connection reset by peer"))

    async def scalars(self, *args: object, **kwargs: object) -> object:
        return await self.execute(*args, **kwargs)

    async def scalar(self, *args: object, **kwargs: object) -> object:
        return await self.execute(*args, **kwargs)
