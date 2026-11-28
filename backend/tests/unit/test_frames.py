from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest
from PIL import Image

from app.enums import MediaType
from app.providers.base import FrameKind
from app.screening.frames import (
    SamplingPolicy,
    UnreadableMediaError,
    VideoTooLongError,
    prepare_file,
    sample_image,
    sample_video,
)
from app.storage import JPEG, MP4, PNG, detect_format

SAMPLING = SamplingPolicy(fps=1.0, max_seconds=60.0, max_side=320, jpeg_quality=80)
FRAME_RATE = 10
SIZE = 64


def write_video(path: Path, seconds: int) -> None:
    picture = np.zeros((SIZE, SIZE, 3), dtype=np.uint8)
    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libx264", rate=FRAME_RATE)
        stream.width = SIZE
        stream.height = SIZE
        stream.pix_fmt = "yuv420p"
        stream.time_base = Fraction(1, FRAME_RATE)
        for _ in range(seconds * FRAME_RATE):
            frame = av.VideoFrame.from_ndarray(picture, format="rgb24")
            container.mux(stream.encode(frame))
        container.mux(stream.encode())


def test_video_is_sampled_once_per_second_and_every_sample_is_scored(tmp_path: Path) -> None:
    video = tmp_path / "six-seconds.mp4"
    write_video(video, seconds=6)

    prepared = prepare_file(video, MediaType.VIDEO, SAMPLING)

    assert prepared.kind is FrameKind.PIXELS
    assert prepared.plan.frames_total == 6
    assert prepared.plan.representatives == (0, 1, 2, 3, 4, 5)
    assert set(prepared.payloads) == set(range(6))


def test_video_longer_than_the_limit_is_refused(tmp_path: Path) -> None:
    video = tmp_path / "long.mp4"
    write_video(video, seconds=3)

    with pytest.raises(VideoTooLongError):
        sample_video(video, SamplingPolicy(fps=1.0, max_seconds=2.0, max_side=320, jpeg_quality=80))


def test_file_that_is_not_media_is_unreadable(tmp_path: Path) -> None:
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"\x00" * 64)

    with pytest.raises(UnreadableMediaError):
        sample_video(broken, SAMPLING)


def test_animated_image_is_refused(tmp_path: Path) -> None:
    animated = tmp_path / "animated.png"
    frames = [Image.new("RGB", (SIZE, SIZE), color) for color in ("red", "blue")]
    frames[0].save(animated, save_all=True, append_images=frames[1:])

    with pytest.raises(UnreadableMediaError):
        sample_image(animated, SAMPLING)


def test_formats_are_detected_from_file_bytes() -> None:
    assert detect_format(b"\xff\xd8\xff\xe0\x00\x10JFIF") is JPEG
    assert detect_format(b"\x89PNG\r\n\x1a\n\x00\x00") is PNG
    assert detect_format(b"\x00\x00\x00\x20ftypisom") is MP4
    assert detect_format(b"\x00\x00\x00\x18ftypheic") is None
    assert detect_format(b"\x00\x00\x00\x14ftypqt  ") is None
    assert detect_format(b"GIF89a\x00\x00\x00\x00") is None
