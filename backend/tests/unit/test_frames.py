from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest

from app.enums import MediaType
from app.providers.base import FrameKind
from app.screening.frames import (
    SamplingPolicy,
    UnreadableMediaError,
    VideoTooLongError,
    prepare_file,
    sample_video,
)
from app.screening.triage import TriagePolicy
from app.storage import JPEG, MP4, PNG, detect_format

SAMPLING = SamplingPolicy(fps=1.0, max_seconds=60.0, max_side=320, jpeg_quality=80)
TRIAGE = TriagePolicy(
    adult_age=18,
    clear_max_skin_ratio=0.05,
    phash_max_distance=8,
    max_skin_delta=0.1,
    max_age_drop=2.0,
)
FRAME_RATE = 10
SIZE = 64
BLOCKS = 8


def scene_picture(seed: int) -> np.ndarray:
    """Coarse random blocks: distinct low-frequency content, so each seed is a different shot."""
    blocks = np.random.default_rng(seed).integers(0, 256, (BLOCKS, BLOCKS), dtype=np.uint8)
    gray = np.kron(blocks, np.ones((SIZE // BLOCKS, SIZE // BLOCKS), dtype=np.uint8))
    return np.repeat(gray[:, :, None], 3, axis=2)


def write_video(path: Path, scenes: list[np.ndarray], seconds_per_scene: int) -> None:
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libx264", rate=FRAME_RATE)
        stream.width = SIZE
        stream.height = SIZE
        stream.pix_fmt = "yuv420p"
        stream.time_base = Fraction(1, FRAME_RATE)
        for picture in scenes:
            for _ in range(seconds_per_scene * FRAME_RATE):
                frame = av.VideoFrame.from_ndarray(picture, format="rgb24")
                container.mux(stream.encode(frame))
        container.mux(stream.encode())


def test_video_is_sampled_once_per_second_and_scored_once_per_shot(tmp_path: Path) -> None:
    video = tmp_path / "two-shots.mp4"
    write_video(video, [scene_picture(1), scene_picture(2)], seconds_per_scene=3)

    prepared = prepare_file(video, MediaType.VIDEO, TRIAGE, SAMPLING)

    assert prepared.kind is FrameKind.PIXELS
    assert prepared.plan.frames_total == 6
    assert prepared.plan.representatives == (0, 3)
    assert set(prepared.payloads) == {0, 3}


def test_video_longer_than_the_limit_is_refused(tmp_path: Path) -> None:
    video = tmp_path / "long.mp4"
    write_video(video, [scene_picture(1)], seconds_per_scene=3)

    with pytest.raises(VideoTooLongError):
        sample_video(video, SamplingPolicy(fps=1.0, max_seconds=2.0, max_side=320, jpeg_quality=80))


def test_file_that_is_not_media_is_unreadable(tmp_path: Path) -> None:
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"\x00" * 64)

    with pytest.raises(UnreadableMediaError):
        sample_video(broken, SAMPLING)


def test_formats_are_detected_from_file_bytes() -> None:
    assert detect_format(b"\xff\xd8\xff\xe0\x00\x10JFIF") is JPEG
    assert detect_format(b"\x89PNG\r\n\x1a\n\x00\x00") is PNG
    assert detect_format(b"\x00\x00\x00\x20ftypisom") is MP4
    assert detect_format(b"GIF89a\x00\x00\x00\x00") is None
