import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Self

import av
from av.container import InputContainer
from av.video.stream import VideoStream
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings
from app.enums import MediaType
from app.providers.base import FrameKind, FramePayload
from app.screening.reasons import SystemReason
from app.screening.triage import TriagePlan, TriagePolicy, triage_signal_frames

TIMESTAMP_TOLERANCE = 1e-6


class MediaRejectedError(Exception):
    reason: SystemReason


class UnreadableMediaError(MediaRejectedError):
    reason = SystemReason.UNREADABLE_MEDIA


class VideoTooLongError(MediaRejectedError):
    reason = SystemReason.VIDEO_TOO_LONG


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


def prepare_file(path: Path, media_type: MediaType, sampling: SamplingPolicy) -> PreparedMedia:
    frames = (
        sample_image(path, sampling)
        if media_type is MediaType.IMAGE
        else sample_video(path, sampling)
    )
    return PreparedMedia(
        kind=FrameKind.PIXELS,
        plan=TriagePlan.every_frame(len(frames)),
        payloads={
            index: FramePayload(index=index, image=jpeg) for index, jpeg in enumerate(frames)
        },
        face_counts=[None] * len(frames),
    )


def sample_image(path: Path, sampling: SamplingPolicy) -> list[bytes]:
    try:
        with Image.open(path) as image:
            if getattr(image, "is_animated", False):
                raise UnreadableMediaError("animated images are not supported")
            image.load()
            return [_encode(ImageOps.exif_transpose(image), sampling)]
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        raise UnreadableMediaError(f"cannot decode image: {error}") from error


def sample_video(path: Path, sampling: SamplingPolicy) -> list[bytes]:
    interval = 1 / sampling.fps
    frames: list[bytes] = []
    try:
        with av.open(str(path)) as container:
            if not container.streams.video:
                raise UnreadableMediaError("no video stream")
            stream = container.streams.video[0]
            stream.thread_type = "AUTO"
            start = float(stream.start_time * stream.time_base) if stream.start_time else 0.0
            duration = _duration_seconds(container, stream)
            if duration is not None and duration > sampling.max_seconds:
                raise VideoTooLongError(f"{duration:.0f} s is longer than {sampling.max_seconds} s")
            next_sample_at = 0.0
            for frame in container.decode(stream):
                if frame.time is None:
                    continue
                timestamp = frame.time - start
                if timestamp + TIMESTAMP_TOLERANCE < next_sample_at:
                    continue
                if timestamp > sampling.max_seconds:
                    raise VideoTooLongError(f"frames past {sampling.max_seconds} s")
                frames.append(_encode(frame.to_image(), sampling))
                samples_taken = math.floor(timestamp / interval + TIMESTAMP_TOLERANCE) + 1
                next_sample_at = samples_taken * interval
    except av.FFmpegError as error:
        raise UnreadableMediaError(f"cannot decode video: {error}") from error
    if not frames:
        raise UnreadableMediaError("video has no decodable frames")
    return frames


def _duration_seconds(container: InputContainer, stream: VideoStream) -> float | None:
    if stream.duration is not None and stream.time_base is not None:
        return float(stream.duration * stream.time_base)
    if container.duration is not None:
        return container.duration / av.time_base
    return None


def _encode(image: Image.Image, sampling: SamplingPolicy) -> bytes:
    thumbnail = image.convert("RGB")
    thumbnail.thumbnail((sampling.max_side, sampling.max_side))
    buffer = BytesIO()
    thumbnail.save(buffer, format="JPEG", quality=sampling.jpeg_quality)
    return buffer.getvalue()
