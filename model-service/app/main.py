import asyncio
import logging
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from typing import Annotated, Any

import structlog
from fastapi import FastAPI, File, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from PIL import Image, UnidentifiedImageError

from app.classifiers import COVERED_LABELS, Classifiers
from app.config import get_settings

logger = structlog.get_logger(__name__)


def configure_logging(level: str) -> None:
    numeric_level = logging.getLevelNamesMapping()[level.upper()]
    logging.basicConfig(level=numeric_level, stream=sys.stdout, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
    )


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        started = time.perf_counter()
        app.state.classifiers = await run_in_threadpool(Classifiers, settings)
        app.state.inference_lock = asyncio.Lock()
        logger.info(
            "models.loaded",
            model_version=app.state.classifiers.version,
            seconds=round(time.perf_counter() - started, 1),
        )
        yield

    app = FastAPI(title="Moderation models", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "model_version": app.state.classifiers.version}

    @app.post("/v1/score")
    async def score(files: Annotated[list[UploadFile], File()]) -> dict[str, Any]:
        if len(files) > settings.max_frames_per_request:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"at most {settings.max_frames_per_request} frames per request",
            )
        images = [await read_image(upload, settings.max_image_bytes) for upload in files]
        classifiers: Classifiers = app.state.classifiers
        async with app.state.inference_lock:
            started = time.perf_counter()
            results = await run_in_threadpool(classifiers.score, images)
            elapsed = time.perf_counter() - started
        logger.info("frames.scored", frames=len(images), seconds=round(elapsed, 3))
        return {
            "model_version": classifiers.version,
            "labels": list(COVERED_LABELS),
            "frames": [
                {"scores": result.scores, "face_count": result.face_count} for result in results
            ],
        }

    return app


async def read_image(upload: UploadFile, max_bytes: int) -> Image.Image:
    data = await upload.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"{upload.filename} is too large")
    try:
        image = Image.open(BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError) as error:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"{upload.filename} is not a readable image"
        ) from error
    return image.convert("RGB")
