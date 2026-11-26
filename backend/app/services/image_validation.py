"""图片内容校验；调用方必须在线程中执行解码。"""

from io import BytesIO
from struct import error as StructError
from typing import BinaryIO

from PIL import Image

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.image_container_budget import ImageDecodeBudget, preflight_container


_FORMATS = {"PNG": "png", "JPEG": "jpg", "GIF": "gif", "WEBP": "webp", "BMP": "bmp"}


def validate_image(data: bytes) -> str:
    """解码图片后返回真实扩展名，不修改原始字节。"""
    if len(data) > settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024:
        raise PayloadTooLargeError(f"图片大小超过限制 ({settings.MAX_UPLOAD_SIZE_MB} MB)")
    try:
        expected_frames = preflight_container(data)
        with Image.open(BytesIO(data), formats=tuple(_FORMATS)) as image:
            detected = _FORMATS.get(image.format)
            if detected is None:
                raise BadRequestError("不支持的图片格式")
            budget = ImageDecodeBudget()
            while True:
                budget.admit(*image.size)
                image.load()
                try:
                    image.seek(budget.frames)
                except EOFError:
                    break
            if expected_frames is not None and budget.frames != expected_frames:
                raise BadRequestError("图片解码帧数与容器不一致")
        return detected
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise PayloadTooLargeError("图片像素超过解码器安全上限") from exc
    except (OSError, ValueError, SyntaxError, EOFError, StructError, IndexError) as exc:
        raise BadRequestError("图片损坏或不完整，无法解码") from exc


def read_image_limited(file: BinaryIO) -> bytes:
    """至多从流中读取编码字节上限加一个字节，不创建资产。"""
    limit = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    file.seek(0)
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = file.read(min(1024 * 1024, limit - size + 1))
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > limit:
            raise PayloadTooLargeError(f"图片大小超过限制 ({settings.MAX_UPLOAD_SIZE_MB} MB)")
        chunks.append(chunk)
