"""Short lived image capabilities, bound to the live share and image revision."""
from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import time
from typing import BinaryIO

from app.config import settings
from app.services.asset_paths import UnsafeImagePath, resolve_image_path, validate_image_reference

IMAGE_URL_TTL = 600


def _owned_reference(question, index: int) -> str:
    images = question.images or []
    if not isinstance(images, list) or index < 0 or index >= len(images):
        raise UnsafeImagePath("image index unavailable")
    reference = images[index]
    if not isinstance(reference, str):
        raise UnsafeImagePath("invalid image reference")
    validate_image_reference(reference)
    if not reference.startswith(f"q/{question.id}/") or len(reference.split("/")) != 3:
        raise UnsafeImagePath("image is not owned by the shared question")
    return reference


def _signature(link, question, index: int, expires: int) -> str:
    # Bind the actual reference as well: historical rows may have no revision yet.
    reference = _owned_reference(question, index)
    payload = json.dumps([link.token, question.id, question.image_revision or 0,
                          index, reference, link.password_hash, expires], separators=(",", ":"))
    return hmac.new(settings.SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()


def image_urls(link, question) -> list[str | None]:
    """Preserve image indices without exposing permanent storage references."""
    if not isinstance(question.images, list):
        return []
    expires = int(time.time()) + IMAGE_URL_TTL
    if link.expires_at:
        from datetime import timezone
        expires = min(expires, int(link.expires_at.replace(tzinfo=timezone.utc).timestamp()))
    urls = []
    for index in range(len(question.images)):
        try:
            signature = _signature(link, question, index, expires)
        except (UnsafeImagePath, ValueError, TypeError):
            urls.append(None)
            continue
        urls.append(f"/api/share/{link.token}/images/{index}?expires={expires}&signature={signature}")
    return urls


def verify_image_signature(link, question, index: int, expires: int, signature: str) -> bool:
    now = int(time.time())
    if (expires <= now or expires > now + IMAGE_URL_TTL
            or len(signature) != 64 or not signature.isascii()):
        return False
    try:
        expected = _signature(link, question, index, expires)
    except (UnsafeImagePath, ValueError, TypeError):
        return False
    return hmac.compare_digest(expected, signature)


def open_shared_image(question, index: int) -> tuple[BinaryIO, str]:
    """Resolve and open only after authorization, before streaming starts."""
    reference = _owned_reference(question, index)
    path = resolve_image_path(settings.upload_dir_path, reference)
    media_type = mimetypes.guess_type(path.name)[0]
    if media_type not in {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}:
        raise UnsafeImagePath("unsupported image")
    return path.open("rb"), media_type
