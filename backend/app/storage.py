from dataclasses import dataclass
from pathlib import Path

import anyio
from fastapi import HTTPException, UploadFile, status

from app.enums import MediaType

CHUNK_BYTES = 1024 * 1024
SIGNATURE_BYTES = 12


@dataclass(frozen=True)
class FileFormat:
    media_type: MediaType
    content_type: str
    extension: str


JPEG = FileFormat(MediaType.IMAGE, "image/jpeg", ".jpg")
PNG = FileFormat(MediaType.IMAGE, "image/png", ".png")
MP4 = FileFormat(MediaType.VIDEO, "video/mp4", ".mp4")


@dataclass(frozen=True)
class StoredFile:
    path: Path
    format: FileFormat
    size: int


def detect_format(head: bytes) -> FileFormat | None:
    """Identify JPG, PNG and MP4 by their first bytes; the declared content type is not trusted."""
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if head[4:8] == b"ftyp":
        return MP4
    return None


async def store_upload(
    upload: UploadFile, media_id: str, directory: Path, max_bytes: int
) -> StoredFile:
    head = await upload.read(SIGNATURE_BYTES)
    file_format = detect_format(head)
    if file_format is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "only JPG, PNG and MP4 files are accepted"
        )
    path = directory / f"{media_id}{file_format.extension}"
    size = len(head)
    try:
        async with await anyio.open_file(path, "wb") as target:
            await target.write(head)
            while chunk := await upload.read(CHUNK_BYTES):
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        status.HTTP_413_CONTENT_TOO_LARGE, f"files are limited to {max_bytes} bytes"
                    )
                await target.write(chunk)
    except BaseException:
        await anyio.Path(path).unlink(missing_ok=True)
        raise
    return StoredFile(path=path, format=file_format, size=size)
