import asyncio
import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.config import Settings
from app.database import SessionFactory
from app.worker import faults
from app.worker.runner import Worker
from tests.integration.fakes import Behaviour, FakePaidApi
from tests.integration.support import (
    ADMIN_VERIFIED,
    MEMBER_VERIFIED,
    drain,
    fetch,
    frame,
    image,
    post_callback,
    scene,
    signed,
    submit,
    video,
)


@pytest.mark.parametrize(
    ("behaviour", "retry_setting", "reason"),
    [
        (Behaviour.TIMEOUT, "retry_max_timeout", "provider_timeout"),
        (Behaviour.RATE_LIMITED, "retry_max_rate_limited", "provider_rate_limited"),
        (Behaviour.SERVER_ERROR, "retry_max_server_error", "provider_unavailable"),
        (Behaviour.MALFORMED, "retry_max_malformed", "provider_malformed_response"),
    ],
)
async def test_each_provider_failure_has_its_own_retry_limit_and_then_holds(
    api: httpx.AsyncClient,
    worker: Worker,
    paid_api: FakePaidApi,
    settings: Settings,
    behaviour: Behaviour,
    retry_setting: str,
    reason: str,
) -> None:
    paid_api.behaviour = behaviour
    media_id = await submit(api, image(), MEMBER_VERIFIED)

    await drain(worker)

    assert len(paid_api.calls_for(media_id)) == 1 + getattr(settings, retry_setting)
    media = await fetch(api, media_id, MEMBER_VERIFIED)
    assert media["status"] == "held"
    assert reason in media["reasons"]
    review = await api.get("/review", headers=ADMIN_VERIFIED.headers)
    assert media_id in [item["id"] for item in review.json()]


@pytest.mark.settings(breaker_failure_threshold=2)
async def test_media_held_during_outage_is_rescreened_when_provider_recovers(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi, settings: Settings
) -> None:
    paid_api.behaviour = Behaviour.SERVER_ERROR
    media_ids = [await submit(api, image(), MEMBER_VERIFIED) for _ in range(3)]
    await drain(worker)
    for media_id in media_ids:
        assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "held"
    calls_during_outage = len(paid_api.calls)

    async def statuses() -> set[str]:
        return {(await fetch(api, media_id, MEMBER_VERIFIED))["status"] for media_id in media_ids}

    paid_api.behaviour = Behaviour.SCORE
    async with asyncio.timeout(10):
        while await statuses() != {"published"}:
            await asyncio.sleep(settings.breaker_cooldown_seconds)
            await worker.run_maintenance_once()
            await drain(worker)

    assert calls_during_outage < 3 * (1 + settings.retry_max_server_error)
    for media_id in media_ids:
        assert paid_api.billed_scorings[media_id] == 1


async def test_long_video_is_scored_through_a_signed_callback_once(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    paid_api.behaviour = Behaviour.ACCEPT_FOR_CALLBACK
    frames = [signals for _ in range(40) for signals in scene(3, skin_ratio=0.3)]
    media_id = await submit(api, video(frames), MEMBER_VERIFIED)
    await drain(worker)
    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "pending"
    sent = paid_api.calls_for(media_id)
    assert len(sent) == 1
    assert len(sent[0].frame_indices) == 40

    body = json.dumps(
        paid_api.score_body(
            {
                "media_id": media_id,
                "frames": [{"index": index, **frames[index]} for index in sent[0].frame_indices],
            }
        )
    ).encode()
    assert (await post_callback(api, body, signature=signed(body))).json()["status"] == "applied"
    duplicate = await post_callback(api, body, signature=signed(body))
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "duplicate"
    await drain(worker)

    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "published"
    assert len(paid_api.calls_for(media_id)) == 1


class SimulatedCrash(BaseException):
    pass


@pytest.mark.settings(fault_injection="crash_after_provider_response")
async def test_worker_crash_after_scoring_reuses_the_result_instead_of_paying_again(
    api: httpx.AsyncClient,
    worker: Worker,
    paid_api: FakePaidApi,
    session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def crash(status: int) -> None:
        raise SimulatedCrash(status)

    monkeypatch.setattr(faults.os, "_exit", crash)
    media_id = await submit(api, image(), MEMBER_VERIFIED)

    with pytest.raises(SimulatedCrash):
        await worker.process_next()
    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "pending"

    async with session_factory() as session, session.begin():
        await session.execute(
            text("UPDATE screening_jobs SET lease_expires_at = now() - interval '1 second'")
        )
        await session.execute(
            text("UPDATE provider_calls SET lease_expires_at = now() - interval '1 second'")
        )
    await worker.run_maintenance_once()
    await drain(worker)

    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "published"
    calls = paid_api.calls_for(media_id)
    assert len(calls) == 2
    assert calls[0].idempotency_key == calls[1].idempotency_key
    assert paid_api.billed_scorings[media_id] == 1


async def test_media_decided_from_local_signals_never_reaches_the_paid_api(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    landscape = await submit(
        api, image(frame(face_count=0, est_age=[], skin_ratio=0.01)), MEMBER_VERIFIED
    )
    child = await submit(api, image(frame(est_age=[15])), MEMBER_VERIFIED)

    await drain(worker)

    assert (await fetch(api, landscape, MEMBER_VERIFIED))["status"] == "published"
    blocked = await fetch(api, child, MEMBER_VERIFIED)
    assert blocked["status"] == "blocked"
    assert "minor" in blocked["reasons"]
    assert paid_api.calls == []


def callback_body(paid_api: FakePaidApi, media_id: str, frames: list[dict[str, Any]]) -> bytes:
    scored = [{"index": index, **signals} for index, signals in enumerate(frames)]
    return json.dumps(paid_api.score_body({"media_id": media_id, "frames": scored})).encode()


async def test_callback_that_arrives_before_the_request_is_recorded_is_sent_again(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    paid_api.behaviour = Behaviour.ACCEPT_FOR_CALLBACK
    paid_api.hold_responses()
    signals = frame()
    media_id = await submit(api, image(signals), MEMBER_VERIFIED)
    attempt = asyncio.create_task(worker.process_next())
    await paid_api.wait_for_calls(1)
    body = callback_body(paid_api, media_id, [signals])

    early = await post_callback(api, body, signature=signed(body))
    paid_api.release_responses()
    await attempt

    assert early.status_code == 503
    assert early.headers["Retry-After"]
    resent = await post_callback(api, body, signature=signed(body))
    assert resent.json()["status"] == "applied"
    await drain(worker)
    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "published"


async def test_malformed_callback_holds_the_media_without_another_paid_call(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    paid_api.behaviour = Behaviour.ACCEPT_FOR_CALLBACK
    media_id = await submit(api, image(), MEMBER_VERIFIED)
    await drain(worker)
    body = json.dumps({"media_id": media_id, "frames": "unavailable"}).encode()

    response = await post_callback(api, body, signature=signed(body))
    await drain(worker)

    assert response.status_code == 400
    media = await fetch(api, media_id, MEMBER_VERIFIED)
    assert media["status"] == "held"
    assert media["reasons"] == ["provider_malformed_response"]
    assert len(paid_api.calls_for(media_id)) == 1


@pytest.mark.settings(provider_callback_deadline_seconds=0.05)
async def test_missing_callback_is_requested_again_with_the_same_key_then_held(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    paid_api.behaviour = Behaviour.ACCEPT_FOR_CALLBACK
    media_id = await submit(api, image(), MEMBER_VERIFIED)

    for _ in range(2):
        await drain(worker)
        await asyncio.sleep(0.1)
        await worker.run_maintenance_once()
    await drain(worker)

    calls = paid_api.calls_for(media_id)
    assert len(calls) == 2
    assert calls[0].idempotency_key == calls[1].idempotency_key
    media = await fetch(api, media_id, MEMBER_VERIFIED)
    assert (media["status"], media["reasons"]) == ("held", ["provider_timeout"])


@pytest.mark.settings(job_max_attempts=2)
async def test_job_that_keeps_coming_back_is_held_after_the_attempt_limit(
    api: httpx.AsyncClient,
    worker: Worker,
    paid_api: FakePaidApi,
    session_factory: SessionFactory,
) -> None:
    media_id = await submit(api, image(), MEMBER_VERIFIED)
    async with session_factory() as session, session.begin():
        await session.execute(text("UPDATE screening_jobs SET attempts = 2"))

    await drain(worker)

    media = await fetch(api, media_id, MEMBER_VERIFIED)
    assert (media["status"], media["reasons"]) == ("held", ["screening_error"])
    assert paid_api.calls == []


@pytest.mark.settings(job_max_attempts=3, breaker_failure_threshold=1, breaker_cooldown_seconds=0.1)
async def test_long_outage_does_not_use_up_the_attempt_limit(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi, settings: Settings
) -> None:
    paid_api.behaviour = Behaviour.SERVER_ERROR
    media_id = await submit(api, image(), MEMBER_VERIFIED)

    async def outage_cycle() -> None:
        await drain(worker)
        await asyncio.sleep(settings.breaker_cooldown_seconds * 2)
        await worker.run_maintenance_once()

    for _ in range(6):
        await outage_cycle()
    probes = len(paid_api.calls_for(media_id))
    paid_api.behaviour = Behaviour.SCORE
    for _ in range(2):
        await outage_cycle()

    assert probes > settings.job_max_attempts
    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "published"
