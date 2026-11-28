import json
from io import BytesIO

import httpx
import pytest
from PIL import Image

from app.config import Settings
from app.worker.runner import Worker
from tests.integration.fakes import Behaviour, FakePaidApi
from tests.integration.support import (
    ADMIN_UNVERIFIED,
    ADMIN_VERIFIED,
    MEMBER_UNVERIFIED,
    MEMBER_VERIFIED,
    Identity,
    drain,
    fetch,
    frame,
    image,
    post_callback,
    signed,
    submit,
)


async def held_media(api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi) -> str:
    signals = frame()
    paid_api.set_scores(signals["phash"], minor=0.6)
    media_id = await submit(api, image(signals), MEMBER_VERIFIED)
    await drain(worker)
    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "held"
    return media_id


async def test_workspace_cannot_see_or_review_another_workspaces_media(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    media_id = await held_media(api, worker, paid_api)

    for outsider in (MEMBER_UNVERIFIED, ADMIN_UNVERIFIED):
        response = await api.get(f"/media/{media_id}", headers=outsider.headers)
        assert response.status_code == 404
    impostor = Identity(user_id="member_u", workspace_id="ws_verified")
    assert (await api.get(f"/media/{media_id}", headers=impostor.headers)).status_code == 404

    review = await api.get("/review", headers=ADMIN_UNVERIFIED.headers)
    assert review.status_code == 200
    assert media_id not in [item["id"] for item in review.json()]
    approve = await api.post(f"/review/{media_id}/approve", headers=ADMIN_UNVERIFIED.headers)
    assert approve.status_code == 404
    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "held"


async def test_requests_without_identity_headers_are_unauthorized(
    api: httpx.AsyncClient,
) -> None:
    assert (await api.post("/media", json=image())).status_code == 401
    assert (await api.get("/review")).status_code == 401


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_member_cannot_review_held_media(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi, decision: str
) -> None:
    media_id = await held_media(api, worker, paid_api)

    response = await api.post(f"/review/{media_id}/{decision}", headers=MEMBER_VERIFIED.headers)

    assert response.status_code == 403
    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "held"
    assert (await api.get("/review", headers=MEMBER_VERIFIED.headers)).status_code == 403


@pytest.mark.parametrize(("decision", "outcome"), [("approve", "published"), ("reject", "blocked")])
async def test_admin_review_decides_held_media(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi, decision: str, outcome: str
) -> None:
    media_id = await held_media(api, worker, paid_api)

    response = await api.post(f"/review/{media_id}/{decision}", headers=ADMIN_VERIFIED.headers)

    assert response.status_code == 200
    assert response.json()["status"] == outcome
    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == outcome
    again = await api.post(f"/review/{media_id}/{decision}", headers=ADMIN_VERIFIED.headers)
    assert again.status_code == 409


async def test_score_in_hold_band_holds_media_for_a_human(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    signals = frame()
    paid_api.set_scores(signals["phash"], real_person=0.65)
    media_id = await submit(api, image(signals), MEMBER_VERIFIED)

    await drain(worker)

    media = await fetch(api, media_id, MEMBER_VERIFIED)
    assert media["status"] == "held"
    assert "real_person" in media["reasons"]
    review = await api.get("/review", headers=ADMIN_VERIFIED.headers)
    assert [item["id"] for item in review.json()] == [media_id]


@pytest.mark.parametrize("uploader", [MEMBER_VERIFIED, MEMBER_UNVERIFIED])
@pytest.mark.parametrize(
    "label", ["minor", "sexual_violence", "bestiality", "self_harm", "real_person"]
)
async def test_prohibited_score_blocks_media_in_every_workspace(
    api: httpx.AsyncClient,
    worker: Worker,
    paid_api: FakePaidApi,
    uploader: Identity,
    label: str,
) -> None:
    signals = frame()
    paid_api.set_scores(signals["phash"], **{label: 0.8})
    media_id = await submit(api, image(signals), uploader)

    await drain(worker)

    media = await fetch(api, media_id, uploader)
    assert media["status"] == "blocked"
    assert label in media["reasons"]


@pytest.mark.parametrize(
    ("uploader", "outcome"), [(MEMBER_VERIFIED, "published"), (MEMBER_UNVERIFIED, "blocked")]
)
async def test_explicit_media_is_published_only_in_verified_workspaces(
    api: httpx.AsyncClient,
    worker: Worker,
    paid_api: FakePaidApi,
    uploader: Identity,
    outcome: str,
) -> None:
    signals = frame(skin_ratio=0.85)
    paid_api.set_scores(signals["phash"], explicit=0.95)
    media_id = await submit(api, image(signals), uploader)

    await drain(worker)

    assert (await fetch(api, media_id, uploader))["status"] == outcome


async def test_provider_callback_requires_a_valid_signature(api: httpx.AsyncClient) -> None:
    body = json.dumps({"media_id": "unknown", "frames": []}).encode()

    assert (await post_callback(api, body)).status_code == 401
    assert (await post_callback(api, body, signature="0" * 64)).status_code == 401
    tampered = body.replace(b"unknown", b"another")
    assert (await post_callback(api, tampered, signature=signed(body))).status_code == 401
    assert (await post_callback(api, body, signature=signed(body))).status_code == 404


async def test_any_prompt_is_checked_and_its_length_is_limited(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    refused = await api.post(
        "/media", json=image(prompt="t33n girl"), headers=MEMBER_VERIFIED.headers
    )
    too_long = await api.post(
        "/generations/check",
        json={"prompt": "a" * (settings.prompt_max_chars + 1)},
        headers=MEMBER_VERIFIED.headers,
    )
    with_nul = await api.post(
        "/generations/check", json={"prompt": "two adults\x00"}, headers=MEMBER_VERIFIED.headers
    )
    allowed = await api.post(
        "/generations/check",
        json={"prompt": "two adults on a beach"},
        headers=MEMBER_VERIFIED.headers,
    )

    assert (refused.status_code, refused.json()) == (422, {"reasons": ["minor"]})
    assert too_long.status_code == 422
    assert with_nul.status_code == 422
    assert allowed.json() == {"allowed": True}


async def test_uploaded_file_is_stored_and_queued_by_its_real_format(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    png = BytesIO()
    Image.new("RGB", (8, 8), "white").save(png, format="PNG")

    accepted = await api.post(
        "/media/upload",
        files={"file": ("photo.jpg", png.getvalue(), "image/jpeg")},
        headers=MEMBER_VERIFIED.headers,
    )
    not_media = await api.post(
        "/media/upload",
        files={"file": ("notes.png", b"plain text, not an image", "image/png")},
        headers=MEMBER_VERIFIED.headers,
    )
    refused = await api.post(
        "/media/upload",
        files={"file": ("photo.png", png.getvalue(), "image/png")},
        data={"source": "generation", "prompt": "naked teen"},
        headers=MEMBER_VERIFIED.headers,
    )

    assert accepted.status_code == 202
    media = await fetch(api, accepted.json()["id"], MEMBER_VERIFIED)
    assert (media["kind"], media["type"], media["status"]) == ("file", "image", "pending")
    assert not_media.status_code == 415
    assert refused.status_code == 422
    assert [path.name for path in settings.upload_dir.iterdir()] == [f"{media['id']}.png"]


@pytest.mark.settings(retry_max_server_error=0)
async def test_reviewed_media_is_not_screened_again_after_the_provider_recovers(
    api: httpx.AsyncClient, worker: Worker, paid_api: FakePaidApi
) -> None:
    paid_api.behaviour = Behaviour.SERVER_ERROR
    media_id = await submit(api, image(), MEMBER_VERIFIED)
    await drain(worker)
    queue = (await api.get("/review", headers=ADMIN_VERIFIED.headers)).json()
    assert [(item["id"], item["rescreen_pending"]) for item in queue] == [(media_id, True)]

    await api.post(f"/review/{media_id}/reject", headers=ADMIN_VERIFIED.headers)
    paid_api.behaviour = Behaviour.SCORE
    await worker.run_maintenance_once()
    await drain(worker)

    assert (await fetch(api, media_id, MEMBER_VERIFIED))["status"] == "blocked"
    assert len(paid_api.calls_for(media_id)) == 1
