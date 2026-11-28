import secrets
from dataclasses import dataclass
from typing import Any

import httpx

from app.providers.signature import sign
from app.worker.runner import Worker

FAKE_PAID_API_URL = "http://paid-api.test"
CALLBACK_SECRET = "test-callback-secret"

TEST_SETTINGS: dict[str, Any] = {
    "moderation_provider": "mock",
    "paid_api_url": FAKE_PAID_API_URL,
    "provider_callback_url": "http://api.test/provider/callback",
    "provider_callback_secret": CALLBACK_SECRET,
    "job_lease_seconds": 30.0,
    "job_heartbeat_seconds": 10.0,
    "job_retry_delay_seconds": 0.0,
    "retry_backoff_base_seconds": 0.0,
    "retry_backoff_max_seconds": 0.0,
    "retry_max_timeout": 1,
    "retry_max_rate_limited": 2,
    "retry_max_server_error": 2,
    "retry_max_malformed": 0,
    "breaker_failure_threshold": 1000,
    "breaker_cooldown_seconds": 0.2,
    "provider_callback_deadline_seconds": 60.0,
}


@dataclass(frozen=True)
class Identity:
    user_id: str
    workspace_id: str

    @property
    def headers(self) -> dict[str, str]:
        return {"X-User-Id": self.user_id, "X-Workspace-Id": self.workspace_id}


ADMIN_VERIFIED = Identity("admin_v", "ws_verified")
MEMBER_VERIFIED = Identity("member_v", "ws_verified")
ADMIN_UNVERIFIED = Identity("admin_u", "ws_unverified")
MEMBER_UNVERIFIED = Identity("member_u", "ws_unverified")


def new_phash() -> str:
    return secrets.token_hex(8)


def frame(**overrides: Any) -> dict[str, Any]:
    """A frame with a visible adult, so local triage alone can never clear it."""
    signals: dict[str, Any] = {
        "skin_ratio": 0.2,
        "face_count": 1,
        "est_age": [31],
        "phash": new_phash(),
        "motion": 0.1,
        "ocr_text": "",
        "scene_change": False,
    }
    signals.update(overrides)
    return signals


def image(frame_signals: dict[str, Any] | None = None, **document: Any) -> dict[str, Any]:
    return {"type": "image", "source": "upload", "frames": [frame_signals or frame()], **document}


def video(frames: list[dict[str, Any]], **document: Any) -> dict[str, Any]:
    return {"type": "video", "source": "upload", "frames": frames, **document}


def scene(length: int, **signals: Any) -> list[dict[str, Any]]:
    """Consecutive near-identical frames of one shot, starting with a scene change."""
    phash = signals.pop("phash", new_phash())
    return [frame(phash=phash, scene_change=position == 0, **signals) for position in range(length)]


async def submit(api: httpx.AsyncClient, document: dict[str, Any], identity: Identity) -> str:
    response = await api.post("/media", json=document, headers=identity.headers)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "pending"
    return body["id"]


async def fetch(api: httpx.AsyncClient, media_id: str, identity: Identity) -> dict[str, Any]:
    response = await api.get(f"/media/{media_id}", headers=identity.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def post_callback(
    api: httpx.AsyncClient, body: bytes, signature: str | None = None
) -> httpx.Response:
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers["X-Signature"] = signature
    return await api.post("/provider/callback", content=body, headers=headers)


def signed(body: bytes) -> str:
    return sign(CALLBACK_SECRET, body)


async def drain(worker: Worker, limit: int = 500) -> int:
    processed = 0
    while await worker.process_next():
        processed += 1
        if processed > limit:
            raise AssertionError("queue did not drain")
    return processed
