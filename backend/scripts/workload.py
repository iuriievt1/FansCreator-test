"""Burst of videos from one workspace, single images from the other, with a provider outage.

Runs inside the compose network:
    docker compose run --rm --no-deps api python scripts/workload.py --outage-mode timeout
"""

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

VERIFIED_MEMBER = {"X-User-Id": "member_v", "X-Workspace-Id": "ws_verified"}
UNVERIFIED_MEMBER = {"X-User-Id": "member_u", "X-Workspace-Id": "ws_unverified"}
UNFINISHED_JOB_STATES = ("queued", "running", "waiting_callback", "parked")
PHASH_BITS = 64


@dataclass
class Upload:
    media_id: str
    workspace: str
    kind: str
    unsafe: bool
    submitted_at: float
    first_decision_at: float | None = None
    published_at: float | None = None
    final_status: str = "pending"


@dataclass
class Observations:
    oldest_waiting_job_age_seconds: float = 0.0
    queue_samples: list[dict[str, Any]] = field(default_factory=list)


def scene_phashes(rng: random.Random, length: int) -> list[str]:
    base = rng.getrandbits(PHASH_BITS)
    hashes = []
    for _ in range(length):
        noise = 0
        for bit in rng.sample(range(PHASH_BITS), rng.randint(0, 2)):
            noise |= 1 << bit
        hashes.append(f"{base ^ noise:016x}")
    return hashes


def adult_frame(rng: random.Random, phash: str, skin_ratio: float, first: bool) -> dict[str, Any]:
    return {
        "skin_ratio": round(skin_ratio + rng.uniform(-0.03, 0.03), 3),
        "face_count": 1,
        "est_age": [rng.randint(24, 45)],
        "phash": phash,
        "motion": round(rng.uniform(0.05, 0.3), 3),
        "ocr_text": "",
        "scene_change": first,
    }


def video_document(rng: random.Random, frames: int, unsafe: bool) -> dict[str, Any]:
    scene_lengths = [frames // 3, frames // 3, frames - 2 * (frames // 3)]
    document_frames = []
    for scene_index, length in enumerate(scene_lengths):
        explicit_scene = unsafe and scene_index == len(scene_lengths) - 1
        skin_ratio = 0.9 if explicit_scene else 0.2
        for position, phash in enumerate(scene_phashes(rng, length)):
            document_frames.append(adult_frame(rng, phash, skin_ratio, first=position == 0))
    return {"type": "video", "source": "upload", "frames": document_frames}


def image_document(rng: random.Random) -> dict[str, Any]:
    phash = scene_phashes(rng, 1)[0]
    return {"type": "image", "source": "upload", "frames": [adult_frame(rng, phash, 0.25, True)]}


async def submit(
    client: httpx.AsyncClient, document: dict[str, Any], headers: dict[str, str]
) -> str:
    response = await client.post("/media", json=document, headers=headers)
    response.raise_for_status()
    return response.json()["id"]


async def set_provider_mode(provider: httpx.AsyncClient, mode: str) -> None:
    response = await provider.post("/_control", json={"mode": mode, "delay_ms": 0})
    response.raise_for_status()
    print(f"[{time.strftime('%H:%M:%S')}] provider mode -> {mode}", file=sys.stderr)


async def run_burst(
    client: httpx.AsyncClient, args: argparse.Namespace, rng: random.Random, started: float
) -> list[Upload]:
    limiter = asyncio.Semaphore(args.submit_concurrency)
    unsafe_flags = [index < args.videos * args.unsafe_share for index in range(args.videos)]
    rng.shuffle(unsafe_flags)
    documents = [video_document(rng, args.video_frames, unsafe) for unsafe in unsafe_flags]

    async def submit_one(document: dict[str, Any], unsafe: bool) -> Upload:
        async with limiter:
            media_id = await submit(client, document, UNVERIFIED_MEMBER)
        return Upload(media_id, "ws_unverified", "video", unsafe, time.monotonic() - started)

    return list(
        await asyncio.gather(
            *(submit_one(d, u) for d, u in zip(documents, unsafe_flags, strict=True))
        )
    )


async def run_trickle(
    client: httpx.AsyncClient,
    args: argparse.Namespace,
    rng: random.Random,
    started: float,
    uploads: list[Upload],
) -> None:
    for _ in range(args.images):
        media_id = await submit(client, image_document(rng), VERIFIED_MEMBER)
        uploads.append(Upload(media_id, "ws_verified", "image", False, time.monotonic() - started))
        await asyncio.sleep(args.image_interval)


async def run_outage(
    provider: httpx.AsyncClient,
    args: argparse.Namespace,
    outage_window: dict[str, float],
    started: float,
) -> None:
    await asyncio.sleep(args.outage_start)
    outage_window["start"] = time.monotonic() - started
    await set_provider_mode(provider, args.outage_mode)
    await asyncio.sleep(args.outage_seconds)
    await set_provider_mode(provider, "ok")
    outage_window["end"] = time.monotonic() - started


async def track_images(
    client: httpx.AsyncClient, images: list[Upload], started: float, done: asyncio.Event
) -> None:
    while not done.is_set():
        for upload in images:
            if upload.published_at is not None:
                continue
            response = await client.get(f"/media/{upload.media_id}", headers=VERIFIED_MEMBER)
            status = response.json()["status"]
            now = time.monotonic() - started
            if status != "pending" and upload.first_decision_at is None:
                upload.first_decision_at = now
            if status == "published":
                upload.published_at = now
        await asyncio.sleep(0.5)


async def observe_queue(
    client: httpx.AsyncClient, observations: Observations, started: float, done: asyncio.Event
) -> None:
    while not done.is_set():
        metrics = (await client.get("/ops/metrics")).json()
        age = metrics["oldest_waiting_job_age_seconds"] or 0.0
        observations.oldest_waiting_job_age_seconds = max(
            observations.oldest_waiting_job_age_seconds, age
        )
        observations.queue_samples.append(
            {
                "t": round(time.monotonic() - started, 1),
                "oldest_age": round(age, 1),
                "jobs": metrics["jobs_by_state"],
            }
        )
        await asyncio.sleep(1.0)


async def wait_until_settled(client: httpx.AsyncClient) -> None:
    while True:
        jobs = (await client.get("/ops/metrics")).json()["jobs_by_state"]
        if sum(jobs.get(state, 0) for state in UNFINISHED_JOB_STATES) == 0:
            return
        await asyncio.sleep(1.0)


def latency_summary(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"count": 0, "p50": None, "p95": None, "max": None}
    ordered = sorted(values)
    p95_index = max(0, round(0.95 * len(ordered)) - 1)
    return {
        "count": len(ordered),
        "p50": round(statistics.median(ordered), 1),
        "p95": round(ordered[p95_index], 1),
        "max": round(ordered[-1], 1),
    }


async def main(args: argparse.Namespace) -> dict[str, Any]:
    rng = random.Random(args.seed)
    async with (
        httpx.AsyncClient(base_url=args.api_url, timeout=30) as client,
        httpx.AsyncClient(base_url=args.provider_url, timeout=30) as provider,
    ):
        await provider.post("/_reset")
        started = time.monotonic()
        outage_window: dict[str, float] = {}
        observations = Observations()
        images: list[Upload] = []
        done = asyncio.Event()

        observer = asyncio.create_task(observe_queue(client, observations, started, done))
        tracker = asyncio.create_task(track_images(client, images, started, done))
        outage = asyncio.create_task(run_outage(provider, args, outage_window, started))
        videos, _ = await asyncio.gather(
            run_burst(client, args, rng, started),
            run_trickle(client, args, rng, started, images),
        )
        await outage
        try:
            async with asyncio.timeout(args.settle_timeout):
                await wait_until_settled(client)
            settled = True
        except TimeoutError:
            settled = False
        done.set()
        await asyncio.gather(observer, tracker)

        uploads = videos + images
        for upload in uploads:
            headers = UNVERIFIED_MEMBER if upload.workspace == "ws_unverified" else VERIFIED_MEMBER
            upload.final_status = (
                await client.get(f"/media/{upload.media_id}", headers=headers)
            ).json()["status"]
        stats = (await provider.get("/_stats")).json()
        invoice = (await provider.get("/_invoice")).json()

    scorings = stats["calls"]
    requests = stats["requests"]
    outage_start, outage_end = outage_window["start"], outage_window["end"]
    during = [u for u in images if outage_start <= u.submitted_at < outage_end]
    after = [u for u in images if u.submitted_at >= outage_end]
    status_counts: dict[str, dict[str, int]] = {}
    for upload in uploads:
        counts = status_counts.setdefault(upload.workspace, {})
        counts[upload.final_status] = counts.get(upload.final_status, 0) + 1

    return {
        "scenario": {
            "videos": args.videos,
            "video_frames": args.video_frames,
            "images": args.images,
            "outage_mode": args.outage_mode,
            "outage_window_seconds": [round(outage_start, 1), round(outage_end, 1)],
            "seed": args.seed,
        },
        "settled": settled,
        "status_counts": status_counts,
        "published_unchecked": sum(
            1 for u in uploads if u.final_status == "published" and scorings.get(u.media_id, 0) == 0
        ),
        "unsafe_published": sum(1 for u in uploads if u.unsafe and u.final_status == "published"),
        "still_pending": sum(1 for u in uploads if u.final_status == "pending"),
        "provider": {
            "requests_per_upload": round(sum(requests.values()) / len(uploads), 3),
            "scorings_per_upload": round(sum(scorings.values()) / len(uploads), 3),
            "max_scorings_for_one_media": max(scorings.values(), default=0),
            "billed_frames": invoice["billed_frames"],
            "spend_usd": invoice["total_usd"],
            "spend_if_every_frame_sent_usd": round(
                (args.videos * args.video_frames + args.images) * invoice["price_per_frame_usd"], 3
            ),
        },
        "oldest_waiting_job_age_seconds": round(observations.oldest_waiting_job_age_seconds, 1),
        "image_seconds_to_first_decision": {
            "submitted_during_outage": latency_summary(
                [u.first_decision_at - u.submitted_at for u in during if u.first_decision_at]
            ),
            "submitted_after_outage": latency_summary(
                [u.first_decision_at - u.submitted_at for u in after if u.first_decision_at]
            ),
        },
        "image_seconds_to_published": {
            "submitted_during_outage": latency_summary(
                [u.published_at - u.submitted_at for u in during if u.published_at]
            ),
            "submitted_after_outage": latency_summary(
                [u.published_at - u.submitted_at for u in after if u.published_at]
            ),
        },
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api-url", default="http://api:8000")
    parser.add_argument("--provider-url", default="http://mock-provider:8001")
    parser.add_argument("--videos", type=int, default=200)
    parser.add_argument("--video-frames", type=int, default=60)
    parser.add_argument("--unsafe-share", type=float, default=0.25)
    parser.add_argument("--images", type=int, default=60)
    parser.add_argument("--image-interval", type=float, default=0.5)
    parser.add_argument("--submit-concurrency", type=int, default=20)
    parser.add_argument("--outage-mode", choices=["timeout", "error"], default="timeout")
    parser.add_argument("--outage-start", type=float, default=1.0)
    parser.add_argument("--outage-seconds", type=float, default=20.0)
    parser.add_argument("--settle-timeout", type=float, default=180.0)
    parser.add_argument("--seed", type=int, default=20261128)
    parser.add_argument("--output", help="also write the JSON report to this path")
    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_args()
    report = asyncio.run(main(arguments))
    rendered = json.dumps(report, indent=2)
    print(rendered)
    if arguments.output:
        with open(arguments.output, "w") as handle:
            handle.write(rendered + "\n")
