"""不创建解码器的图片容器预算预检，仅供完整图片校验调用。"""

from collections.abc import Iterator
from zlib import crc32

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError


_GIF_EXTENSION_SIZES = {0xF9: 4, 0xFF: 11, 0x01: 12}


def _require(condition: bool) -> None:
    if not condition:
        raise BadRequestError("图片容器损坏或不完整")


def _pixels(width: int, height: int) -> int:
    _require(width > 0 and height > 0)
    pixels = width * height
    if pixels > settings.IMAGE_MAX_FRAME_PIXELS:
        raise PayloadTooLargeError(f"图片单帧像素超过上限 {settings.IMAGE_MAX_FRAME_PIXELS}")
    return pixels


def _check_totals(frames: int, pixels: int) -> None:
    if frames > settings.IMAGE_MAX_FRAMES:
        raise PayloadTooLargeError(f"图片帧数超过上限 {settings.IMAGE_MAX_FRAMES}")
    if pixels > settings.IMAGE_MAX_TOTAL_PIXELS:
        raise PayloadTooLargeError(f"图片累计像素超过上限 {settings.IMAGE_MAX_TOTAL_PIXELS}")


class ImageDecodeBudget:
    """容器预检与实际解码共用预算；两阶段使用独立计数器。"""
    def __init__(self) -> None:
        self.frames = 0
        self.pixels = 0

    def admit(self, width: int, height: int) -> None:
        self.frames += 1
        self.pixels += _pixels(width, height)
        _check_totals(self.frames, self.pixels)


def preflight_container(data: bytes) -> int | None:
    """返回受完整性预检的帧数，未需要专门容器预检的格式返回 None。"""
    view = memoryview(data)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return _preflight_png(view)
    if data.startswith((b"GIF87a", b"GIF89a")):
        return _preflight_gif(view)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return _preflight_webp(view)
    return None


def _preflight_png(data: memoryview) -> int:
    """校验所有 chunk 的范围/CRC（包含 Pillow.verify 跳过的 IEND）。"""
    position = 8
    width = height = 0
    declared_frames: int | None = None
    animation_frames = 0
    has_idat = False
    budget = ImageDecodeBudget()
    while position < len(data):
        _require(position + 12 <= len(data))
        length = int.from_bytes(data[position:position + 4], "big")
        payload = position + 8
        end = payload + length
        _require(end + 4 <= len(data))
        tag = bytes(data[position + 4:payload])
        _require(crc32(data[position + 4:end]) == int.from_bytes(data[end:end + 4], "big"))
        if position == 8:
            _require(tag == b"IHDR" and length == 13)
        if tag == b"IHDR":
            _require(position == 8 and length == 13)
            width = int.from_bytes(data[payload:payload + 4], "big")
            height = int.from_bytes(data[payload + 4:payload + 8], "big")
            _pixels(width, height)
        elif tag == b"acTL":
            _require(length == 8 and declared_frames is None and not has_idat)
            declared_frames = int.from_bytes(data[payload:payload + 4], "big")
            _require(declared_frames > 0)
            _check_totals(declared_frames, width * height * declared_frames)
        elif tag == b"fcTL":
            _require(length == 26 and declared_frames is not None)
            frame_width = int.from_bytes(data[payload + 4:payload + 8], "big")
            frame_height = int.from_bytes(data[payload + 8:payload + 12], "big")
            x = int.from_bytes(data[payload + 12:payload + 16], "big")
            y = int.from_bytes(data[payload + 16:payload + 20], "big")
            _pixels(frame_width, frame_height)
            _require(x + frame_width <= width and y + frame_height <= height)
            animation_frames += 1
            budget.admit(width, height)
        elif tag == b"IDAT":
            if not has_idat and animation_frames == 0:
                # APNG may have a separate default image before its animation.
                budget.admit(width, height)
            has_idat = True
        elif tag == b"IEND":
            _require(length == 0 and has_idat)
            _require(declared_frames is None or declared_frames == animation_frames)
            return budget.frames
        position = end + 4
    raise BadRequestError("PNG 图片损坏或不完整，缺少 IEND")


def _skip_gif_subblocks(data: memoryview, position: int) -> int:
    while position < len(data):
        length = data[position]
        position += 1
        _require(position + length <= len(data))
        if length == 0:
            return position
        position += length
    raise BadRequestError("GIF 图片数据块不完整")


def _preflight_gif(data: memoryview) -> int:
    """在 GIF open/seek 分配处置画布前检查描述符，不解码 LZW。"""
    _require(len(data) >= 13)
    width = int.from_bytes(data[6:8], "little")
    height = int.from_bytes(data[8:10], "little")
    _pixels(width, height)
    flags = data[10]
    position = 13 + ((3 << ((flags & 7) + 1)) if flags & 128 else 0)
    _require(position <= len(data))
    budget = ImageDecodeBudget()
    while position < len(data):
        marker = data[position]
        position += 1
        if marker == 0x3B:
            _require(budget.frames > 0)
            return budget.frames
        if marker == 0x21:
            _require(position + 2 <= len(data))
            label, block_size = data[position], data[position + 1]
            _require(label not in _GIF_EXTENSION_SIZES or block_size == _GIF_EXTENSION_SIZES[label])
            position = _skip_gif_subblocks(data, position + 1)
        elif marker == 0x2C:
            _require(position + 9 <= len(data))
            x = int.from_bytes(data[position:position + 2], "little")
            y = int.from_bytes(data[position + 2:position + 4], "little")
            frame_width = int.from_bytes(data[position + 4:position + 6], "little")
            frame_height = int.from_bytes(data[position + 6:position + 8], "little")
            _require(frame_width > 0 and frame_height > 0)
            width, height = max(width, x + frame_width), max(height, y + frame_height)
            budget.admit(width, height)
            flags = data[position + 8]
            position += 9 + ((3 << ((flags & 7) + 1)) if flags & 128 else 0)
            _require(position < len(data))
            position = _skip_gif_subblocks(data, position + 1)  # LZW code size
        else:
            raise BadRequestError("GIF 图片块标识无效")
    raise BadRequestError("GIF 图片损坏或不完整，缺少终止标记")


def _webp_dimensions(tag: bytes, payload: memoryview) -> tuple[int, int]:
    if tag == b"VP8X":
        _require(len(payload) == 10)
        return (1 + int.from_bytes(payload[4:7], "little"),
                1 + int.from_bytes(payload[7:10], "little"))
    if tag == b"VP8 ":
        _require(len(payload) >= 10 and payload[3:6] == b"\x9d\x01\x2a")
        return (int.from_bytes(payload[6:8], "little") & 0x3FFF,
                int.from_bytes(payload[8:10], "little") & 0x3FFF)
    _require(tag == b"VP8L" and len(payload) >= 5 and payload[0] == 0x2F)
    bits = int.from_bytes(payload[1:5], "little")
    return 1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF)


def _webp_chunks(data: memoryview, start: int, end: int) -> Iterator[tuple[bytes, memoryview]]:
    """零拷贝逐条遍历 RIFF chunk，不构造元数据列表。"""
    position = start
    while position < end:
        _require(position + 8 <= end)
        size = int.from_bytes(data[position + 4:position + 8], "little")
        payload = position + 8
        chunk_end = payload + size
        next_position = chunk_end + (size & 1)
        _require(next_position <= end)
        if size & 1:
            _require(data[chunk_end] == 0)
        yield bytes(data[position:position + 4]), data[payload:chunk_end]
        position = next_position


def _preflight_webp(data: memoryview) -> int:
    """原生 WebPAnimDecoder 创建前检查画布和动画 chunk 预算。"""
    _require(len(data) >= 20)
    end = 8 + int.from_bytes(data[4:8], "little")
    _require(20 <= end <= len(data))
    chunks = _webp_chunks(data, 12, end)
    tag, payload = next(chunks)
    width, height = _webp_dimensions(tag, payload)
    _pixels(width, height)
    animated = tag == b"VP8X" and bool(payload[0] & 2)
    budget = ImageDecodeBudget()
    for tag, payload in chunks:
        if tag == b"ANMF":
            _require(animated and len(payload) >= 16)
            budget.admit(width, height)
            x = 2 * int.from_bytes(payload[0:3], "little")
            y = 2 * int.from_bytes(payload[3:6], "little")
            frame_width = 1 + int.from_bytes(payload[6:9], "little")
            frame_height = 1 + int.from_bytes(payload[9:12], "little")
            _pixels(frame_width, frame_height)
            _require(x + frame_width <= width and y + frame_height <= height)
            bitstreams = 0
            for subtag, subpayload in _webp_chunks(payload, 16, len(payload)):
                if subtag in (b"VP8 ", b"VP8L"):
                    actual_width, actual_height = _webp_dimensions(subtag, subpayload)
                    _pixels(actual_width, actual_height)
                    _require((actual_width, actual_height) == (frame_width, frame_height))
                    bitstreams += 1
            _require(bitstreams == 1)
        elif tag in (b"VP8 ", b"VP8L"):
            actual_width, actual_height = _webp_dimensions(tag, payload)
            _pixels(actual_width, actual_height)
            _require(not animated and (actual_width, actual_height) == (width, height))
        elif tag == b"VP8X":
            raise BadRequestError("WebP 图片重复声明画布")
    if not animated:
        budget.admit(width, height)
    _require(budget.frames > 0)
    return budget.frames
