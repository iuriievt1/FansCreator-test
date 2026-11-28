from dataclasses import dataclass
from pathlib import Path

import anyio
from fastapi import HTTPException, UploadFile, status

from app.enums import MediaType

CHUNK_BYTES = 1024 * 1024
SIGNATURE_BYTES = 12
MP4_BRANDS = frozenset(
    {b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"dash", b"M4V "}
)


@dataclass(frozen=True)
class FileFormat:
    media_type: MediaType
    extension: str


JPEG = FileFormat(MediaType.IMAGE, ".jpg")
PNG = FileFormat(MediaType.IMAGE, ".png")
MP4 = FileFormat(MediaType.VIDEO, ".mp4")


@dataclass(frozen=True)
class StoredFile:
    path: Path
    format: FileFormat
    size: int


def detect_format(head: bytes) -> FileFormat | None:
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if head[4:8] == b"ftyp" and head[8:12] in MP4_BRANDS:
        return MP4
    return None


async def store_upload(upload: UploadFile, media_id: str, directory: Path) -> StoredFile:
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
                await target.write(chunk)
    except BaseException:
        await discard_upload(path)
        raise
    return StoredFile(path=path, format=file_format, size=size)


async def discard_upload(path: Path) -> None:
    await anyio.Path(path).unlink(missing_ok=True)
