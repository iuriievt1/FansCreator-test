"""Turn stored media into frames ready to be screened."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Self

import av
import imagehash
from PIL import Image, UnidentifiedImageError

from app.config import Settings
from app.enums import MediaType
from app.providers.base import FrameKind, FramePayload
from app.screening.triage import (
    TriagePlan,
    TriagePolicy,
    triage_pixel_frames,
    triage_signal_frames,
)

TIMESTAMP_TOLERANCE = 1e-6


class UnreadableMediaError(Exception):
    pass


class VideoTooLongError(Exception):
    pass


@dataclass(frozen=True)
class SamplingPolicy:
    fps: float
    max_seconds: float
    max_side: int
    jpeg_quality: int

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(
            fps=settings.video_sample_fps,
            max_seconds=settings.video_max_seconds,
            max_side=settings.frame_max_side,
            jpeg_quality=settings.frame_jpeg_quality,
        )


@dataclass(frozen=True)
class SampledFrame:
    timestamp: float
    phash: str
    jpeg: bytes


@dataclass(frozen=True)
class PreparedMedia:
    kind: FrameKind
    plan: TriagePlan
    payloads: Mapping[int, FramePayload]
    face_counts: Sequence[int | None]


def prepare_document(frames: Sequence[Mapping[str, Any]], policy: TriagePolicy) -> PreparedMedia:
    plan = triage_signal_frames(frames, policy)
    return PreparedMedia(
        kind=FrameKind.SIGNALS,
        plan=plan,
        payloads={
            index: FramePayload(index=index, signals=frames[index])
            for index in plan.representatives
        },
        face_counts=[int(frame["face_count"]) for frame in frames],
    )


def prepare_file(
    path: Path, media_type: MediaType, triage: TriagePolicy, sampling: SamplingPolicy
) -> PreparedMedia:
    frames = (
        sample_image(path, sampling)
        if media_type is MediaType.IMAGE
        else sample_video(path, sampling)
    )
    plan = triage_pixel_frames([frame.phash for frame in frames], triage)
    return PreparedMedia(
        kind=FrameKind.PIXELS,
        plan=plan,
        payloads={
            index: FramePayload(index=index, image=frames[index].jpeg)
            for index in plan.representatives
        },
        face_counts=[None] * len(frames),
    )


def sample_image(path: Path, sampling: SamplingPolicy) -> list[SampledFrame]:
    try:
        with Image.open(path) as image:
            image.load()
            return [_sample(image.convert("RGB"), 0.0, sampling)]
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        raise UnreadableMediaError(f"cannot decode image: {error}") from error


def sample_video(path: Path, sampling: SamplingPolicy) -> list[SampledFrame]:
    """Take the first decoded frame at or after every 1/fps second, through to the last frame."""
    interval = 1 / sampling.fps
    frames: list[SampledFrame] = []
    try:
        with av.open(str(path)) as container:
            if not container.streams.video:
                raise UnreadableMediaError("no video stream")
            stream = container.streams.video[0]
            stream.thread_type = "AUTO"
            duration = _duration_seconds(container, stream)
            if duration is not None and duration > sampling.max_seconds:
                raise VideoTooLongError(f"{duration:.0f} s is longer than {sampling.max_seconds} s")
            next_sample_at = 0.0
            for frame in container.decode(stream):
                timestamp = frame.time
                if timestamp is None or timestamp + TIMESTAMP_TOLERANCE < next_sample_at:
                    continue
                if timestamp > sampling.max_seconds:
                    raise VideoTooLongError(f"frames past {sampling.max_seconds} s")
                frames.append(_sample(frame.to_image(), timestamp, sampling))
                samples_taken = math.floor(timestamp / interval + TIMESTAMP_TOLERANCE) + 1
                next_sample_at = samples_taken * interval
    except av.FFmpegError as error:
        raise UnreadableMediaError(f"cannot decode video: {error}") from error
    if not frames:
        raise UnreadableMediaError("video has no decodable frames")
    return frames


def _duration_seconds(container: Any, stream: Any) -> float | None:
    if stream.duration is not None and stream.time_base is not None:
        return float(stream.duration * stream.time_base)
    if container.duration is not None:
        return container.duration / av.time_base
    return None


def _sample(image: Image.Image, timestamp: float, sampling: SamplingPolicy) -> SampledFrame:
    phash = str(imagehash.phash(image))
    thumbnail = image.copy()
    thumbnail.thumbnail((sampling.max_side, sampling.max_side))
    buffer = BytesIO()
    thumbnail.save(buffer, format="JPEG", quality=sampling.jpeg_quality)
    return SampledFrame(timestamp=timestamp, phash=phash, jpeg=buffer.getvalue())
