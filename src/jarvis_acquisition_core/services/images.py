from __future__ import annotations

import hashlib
from pathlib import Path
from typing import BinaryIO

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import ListingImageRecord
from ..security import validate_public_url


class ImageDownloadError(RuntimeError):
    pass


_MAGIC = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/webp": (b"RIFF",),
}


def _valid_magic(content_type: str, data: bytes) -> bool:
    prefixes = _MAGIC.get(content_type)
    if not prefixes or not any(data.startswith(prefix) for prefix in prefixes):
        return False
    return content_type != "image/webp" or (len(data) >= 12 and data[8:12] == b"WEBP")


def store_manual_image(
    session: Session,
    listing_id: str,
    source: BinaryIO,
    *,
    filename: str,
    content_type: str,
    destination: Path,
    max_bytes: int,
) -> ListingImageRecord:
    if content_type not in _MAGIC:
        raise ImageDownloadError("Only JPEG, PNG, and WebP screenshots are accepted")
    data = source.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ImageDownloadError("Image exceeds configured size limit")
    if not data or not _valid_magic(content_type, data):
        raise ImageDownloadError("Image content does not match its declared type")
    digest = hashlib.sha256(data).hexdigest()
    extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}[content_type]
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / f"{digest}{extension}"
    if not path.exists():
        path.write_bytes(data)
    position = (
        session.scalar(
            select(func.count())
            .select_from(ListingImageRecord)
            .where(ListingImageRecord.listing_id == listing_id)
        )
        or 0
    )
    record = ListingImageRecord(
        listing_id=listing_id,
        source_url=f"manual-upload://{digest}/{filename}",
        position=position,
        download_status="DOWNLOADED",
        local_path=str(path),
        sha256=digest,
        content_type=content_type,
        byte_size=len(data),
    )
    session.add(record)
    session.flush()
    return record


async def download_listing_image(
    session: Session,
    image_id: str,
    destination: Path,
    *,
    max_bytes: int,
    client: httpx.AsyncClient | None = None,
) -> ListingImageRecord:
    image = session.get(ListingImageRecord, image_id)
    if image is None:
        raise LookupError("Listing image not found")
    validate_public_url(image.source_url, resolve_dns=True)
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=httpx.Timeout(20.0), follow_redirects=False)
    try:
        async with http.stream("GET", image.source_url) as response:
            if response.is_redirect:
                raise ImageDownloadError("Image redirects are refused; import the final public URL")
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").split(";", maxsplit=1)[0]
            if content_type not in _MAGIC:
                raise ImageDownloadError("Remote content must be JPEG, PNG, or WebP")
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise ImageDownloadError("Image exceeds configured size limit")
                chunks.append(chunk)
        data = b"".join(chunks)
        if not _valid_magic(content_type, data):
            raise ImageDownloadError("Remote image content does not match its declared type")
        digest = hashlib.sha256(data).hexdigest()
        extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}.get(
            content_type, ".img"
        )
        destination.mkdir(parents=True, exist_ok=True)
        path = destination / f"{digest}{extension}"
        path.write_bytes(data)
        image.download_status = "DOWNLOADED"
        image.local_path = str(path)
        image.sha256 = digest
        image.content_type = content_type
        image.byte_size = size
        session.flush()
        return image
    except Exception:
        image.download_status = "FAILED"
        raise
    finally:
        if owns_client:
            await http.aclose()
