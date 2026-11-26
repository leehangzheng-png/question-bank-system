"""图片保存接口必须完整解码后才发布资产。"""

from io import BytesIO

import pytest
from PIL import Image

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.image_service import ImageService
from app.services.smart_doc_parser import SmartDocParser


def image_bytes(format="PNG", size=(4, 4), frames=1):
    stream = BytesIO()
    with Image.new("RGB", size, "red") as first:
        if frames == 1:
            first.save(stream, format=format)
        else:
            others = [Image.new("RGB", size, (i * 71 % 256, (i + 1) * 137 % 256, i * 193 % 256))
                      for i in range(frames - 1)]
            try:
                first.save(stream, format=format, save_all=True, append_images=others,
                           duration=50, loop=0, optimize=False, lossless=True)
            finally:
                for frame in others:
                    frame.close()
    return stream.getvalue()


@pytest.fixture
def image_store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    return ImageService()


def test_save_rejects_magic_only_image_without_creating_asset(image_store, tmp_path):
    with pytest.raises(BadRequestError):
        image_store.save_bytes(b"\x89PNG\r\n\x1a\nnot-an-image", 1, 0)
    assert not list(tmp_path.rglob("*"))


def test_save_enforces_frame_pixel_limit_before_publishing(image_store, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    exact = image_bytes(size=(4, 4))
    path = image_store.save_bytes(exact, 1, 0)
    assert (tmp_path / path).read_bytes() == exact
    with pytest.raises(PayloadTooLargeError, match="像素"):
        image_store.save_bytes(image_bytes(size=(17, 1)), 1, 1)
    assert list(tmp_path.rglob("*.png")) == [tmp_path / path]


@pytest.mark.parametrize("format", ["GIF", "PNG", "WEBP"])
def test_animation_frame_budget_accepts_exact_limit_and_rejects_extra_frame(
    image_store, tmp_path, monkeypatch, format,
):
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAMES", 2)
    exact = image_bytes(format=format, frames=2)
    path = image_store.save_bytes(exact, 1, 0)
    assert (tmp_path / path).read_bytes() == exact
    with pytest.raises(PayloadTooLargeError, match="帧数"):
        image_store.save_bytes(image_bytes(format=format, frames=3), 1, 1)
    assert len(list(tmp_path.rglob("*.*"))) == 1


@pytest.mark.parametrize("format", ["PNG", "GIF", "WEBP"])
def test_cumulative_pixel_budget_includes_every_frame(image_store, tmp_path, monkeypatch, format):
    monkeypatch.setattr(settings, "IMAGE_MAX_TOTAL_PIXELS", 32)
    exact = image_bytes(format=format, size=(4, 4), frames=2)
    path = image_store.save_bytes(exact, 1, 0)
    with pytest.raises(PayloadTooLargeError, match="累计像素"):
        image_store.save_bytes(image_bytes(format=format, size=(4, 4), frames=3), 1, 1)
    assert (tmp_path / path).read_bytes() == exact
    assert len(list(tmp_path.rglob("*.*"))) == 1


def test_save_rejects_bad_png_crc_even_when_pixels_can_decode(image_store, tmp_path):
    data = bytearray(image_bytes())
    marker = data.index(b"IDAT")
    length = int.from_bytes(data[marker - 4:marker], "big")
    data[marker + 4 + length] ^= 1
    with pytest.raises(BadRequestError):
        image_store.save_bytes(bytes(data), 1, 0)
    assert not list(tmp_path.rglob("*"))


@pytest.mark.parametrize("entry", ["bytes", "stream"])
def test_all_save_interfaces_enforce_encoded_byte_budget(image_store, tmp_path, monkeypatch, entry):
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)
    limit = 1024 * 1024
    png = image_bytes()
    exact = png + b"x" * (limit - len(png))
    def save(data, seq):
        return (image_store.save_bytes(data, 1, seq) if entry == "bytes"
                else image_store.save(BytesIO(data), 1, seq))
    path = save(exact, 0)
    with pytest.raises(PayloadTooLargeError, match="大小"):
        save(exact + b"x", 1)
    assert (tmp_path / path).read_bytes() == exact
    assert len(list(tmp_path.rglob("*.*"))) == 1


def test_smart_document_rejects_bad_image_and_cleans_all_staged_files(tmp_path, monkeypatch):
    from docx import Document
    from zipfile import ZipFile, ZIP_DEFLATED
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    source = tmp_path / "mixed.docx"
    document = Document()
    document.add_paragraph("第一道题和第二道题")
    document.add_picture(BytesIO(image_bytes()))
    document.add_picture(BytesIO(image_bytes(size=(5, 5))))
    document.save(source)
    # Keep a real readable DOCX and replace only the second image payload.
    with ZipFile(source) as archive:
        parts = [(item.filename, archive.read(item.filename)) for item in archive.infolist()]
    with ZipFile(source, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in parts:
            archive.writestr(name, b"\x89PNG\r\n\x1a\ninvalid" if name == "word/media/image2.png" else data)
    with pytest.raises(BadRequestError):
        SmartDocParser().parse(source)
    assert not list((tmp_path / "uploads").rglob("img_*"))


def test_gif_without_trailer_is_rejected_even_if_all_frames_decode(image_store, tmp_path):
    truncated = image_bytes(format="GIF", frames=2)[:-1]
    with pytest.raises(BadRequestError):
        image_store.save_bytes(truncated, 1, 0)
    assert not list(tmp_path.rglob("*"))


@pytest.mark.parametrize("format", ["PNG", "JPEG", "GIF", "BMP", "WEBP"])
def test_save_preserves_real_image_bytes_and_uses_actual_format(image_store, tmp_path, format):
    data = image_bytes(format=format)
    path = image_store.save(BytesIO(data), 1, 0, "misleading.png")
    assert path.endswith(".jpg" if format == "JPEG" else f".{format.lower()}")
    assert (tmp_path / path).read_bytes() == data


@pytest.mark.parametrize("format", ["PNG", "JPEG", "GIF", "BMP", "WEBP"])
def test_truncated_pixel_payload_is_rejected(image_store, tmp_path, format):
    data = image_bytes(format=format, size=(20, 20))
    with pytest.raises(BadRequestError):
        image_store.save_bytes(data[:len(data) // 2], 1, 0)
    assert not list(tmp_path.rglob("*"))


def test_later_animation_frame_damage_is_rejected(image_store, tmp_path):
    data = bytearray(image_bytes(format="PNG", frames=3))
    # Corrupt the final frame's compressed bytes, keeping the first valid.
    marker = data.rindex(b"fdAT")
    data[marker + 8] ^= 255
    with pytest.raises(BadRequestError):
        image_store.save_bytes(bytes(data), 1, 0)
    assert not list(tmp_path.rglob("*"))


@pytest.mark.parametrize("dimensions", [(6000, 4000), (30000, 30000)])
def test_huge_declared_canvas_is_rejected_without_allocating_pixels(
    image_store, tmp_path, dimensions,
):
    from zlib import crc32
    data = bytearray(image_bytes())
    width, height = dimensions
    data[16:24] = width.to_bytes(4, "big") + height.to_bytes(4, "big")
    data[29:33] = crc32(data[12:29]).to_bytes(4, "big")
    with pytest.raises(PayloadTooLargeError):
        image_store.save_bytes(bytes(data), 1, 0)
    assert not list(tmp_path.rglob("*"))


@pytest.mark.asyncio
async def test_http_upload_exposes_image_errors_and_preserves_valid_payload(
    client, auth_headers, tmp_path, monkeypatch,
):
    from app.api.images import image_service
    monkeypatch.setattr(image_service, "_upload_root", tmp_path)
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    bad = await client.post("/api/images/upload/1", headers=auth_headers,
                            files={"file": ("bad.png", b"\x89PNG\r\n\x1a\ninvalid")})
    assert bad.status_code == 400
    over = await client.post("/api/images/upload/1", headers=auth_headers,
                             files={"file": ("big.png", image_bytes(size=(17, 1)))})
    assert over.status_code == 413
    assert not list(tmp_path.rglob("*"))
    from tests.conftest import create_test_question, create_test_subject
    subject=await create_test_subject(client,headers=auth_headers)
    question=await create_test_question(client,subject["id"],headers=auth_headers)
    data = image_bytes(format="JPEG")
    good = await client.post(f"/api/images/upload/{question['id']}", headers=auth_headers,
                             files={"file": ("misleading.png", data)})
    assert good.status_code == 200
    path = good.json()["data"]["path"]
    assert path.endswith(".jpg")
    assert (tmp_path / path).read_bytes() == data


@pytest.mark.asyncio
async def test_tracked_save_cannot_publish_invalid_decoding(image_store, tmp_path):
    attempted = []
    with pytest.raises(BadRequestError):
        await image_store.save_bytes_tracked(b"\x89PNG\r\n\x1a\ninvalid", 1, 0, attempted)
    assert not list(tmp_path.rglob("*"))


def test_oversize_stream_reader_stops_at_budget_plus_one_byte(image_store, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)
    data = BytesIO(b"x" * (3 * 1024 * 1024))
    with pytest.raises(PayloadTooLargeError):
        image_store.save(data, 1, 0)
    assert data.tell() == 1024 * 1024 + 1
    assert not list(tmp_path.rglob("*"))


def test_webp_pixel_budget_is_checked_before_native_decoder_construction(
    image_store, monkeypatch,
):
    from PIL import WebPImagePlugin
    data = image_bytes(format="WEBP")
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 15)
    def unsafe_decoder(_data):
        raise AssertionError("native decoder reached before rejecting oversized canvas")
    monkeypatch.setattr(WebPImagePlugin._webp, "WebPAnimDecoder", unsafe_decoder)
    with pytest.raises(PayloadTooLargeError):
        image_store.save_bytes(data, 1, 0)


def test_gif_later_frame_cannot_allocate_disposal_canvas_over_budget(image_store, monkeypatch):
    stream = BytesIO()
    first = Image.new("RGB", (4, 4), "red")
    second = Image.new("RGB", (4, 4), "blue")
    try:
        first.save(stream, format="GIF", save_all=True, append_images=[second],
                   disposal=2, optimize=False)
    finally:
        first.close()
        second.close()
    data = bytearray(stream.getvalue())
    # A GIF image descriptor starts with separator, origin and frame size.
    descriptor = data.rindex(b"\x2c\x00\x00\x00\x00\x04\x00\x04\x00") + 1
    data[descriptor + 4:descriptor + 6] = (17).to_bytes(2, "little")
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAME_PIXELS", 16)
    real_fill = Image.core.fill
    def bounded_fill(mode, size, color):
        if size[0] * size[1] > 16:
            raise AssertionError("disposal canvas allocation exceeded pixel budget")
        return real_fill(mode, size, color)
    monkeypatch.setattr(Image.core, "fill", bounded_fill)
    with pytest.raises(PayloadTooLargeError):
        image_store.save_bytes(bytes(data), 1, 0)


@pytest.mark.parametrize("damage", ["missing_crc", "wrong_crc"])
def test_png_requires_complete_and_correct_iend_crc(image_store, damage):
    data = bytearray(image_bytes())
    if damage == "missing_crc":
        data = data[:-4]
    else:
        data[-1] ^= 255
    with pytest.raises(BadRequestError):
        image_store.save_bytes(bytes(data), 1, 0)


@pytest.mark.parametrize("suffix", [b"!\xf9\x01\x00\x00;", b"!\xf9\x01\x01\x00;", b"!;"])
def test_malformed_gif_extension_is_a_client_error(image_store, suffix):
    data = image_bytes(format="GIF")[:-1] + suffix
    with pytest.raises(BadRequestError):
        image_store.save_bytes(data, 1, 0)


def test_apng_default_image_counts_toward_budget(image_store, tmp_path, monkeypatch):
    stream = BytesIO()
    frames = [Image.new("RGB", (4, 4), color) for color in ("red", "blue", "green")]
    try:
        frames[0].save(stream, format="PNG", save_all=True, append_images=frames[1:],
                       default_image=True, duration=50)
    finally:
        for frame in frames:
            frame.close()
    data = stream.getvalue()
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAMES", 3)
    monkeypatch.setattr(settings, "IMAGE_MAX_TOTAL_PIXELS", 48)
    path = image_store.save_bytes(data, 1, 0)
    assert (tmp_path / path).read_bytes() == data
    monkeypatch.setattr(settings, "IMAGE_MAX_FRAMES", 2)
    with pytest.raises(PayloadTooLargeError):
        image_store.save_bytes(data, 1, 1)


def test_apng_declared_frame_count_must_match_container(image_store):
    from zlib import crc32
    data = bytearray(image_bytes(format="PNG", frames=2))
    tag = data.index(b"acTL")
    data[tag + 4:tag + 8] = (3).to_bytes(4, "big")
    data[tag + 12:tag + 16] = crc32(data[tag:tag + 12]).to_bytes(4, "big")
    with pytest.raises(BadRequestError):
        image_store.save_bytes(bytes(data), 1, 0)


def test_static_lossless_webp_preserves_transparency_and_bytes(image_store, tmp_path):
    stream = BytesIO()
    with Image.new("RGBA", (4, 4), (20, 70, 180, 80)) as image:
        image.save(stream, format="WEBP", lossless=True)
    data = stream.getvalue()
    path = image_store.save_bytes(data, 1, 0)
    assert (tmp_path / path).read_bytes() == data


@pytest.mark.parametrize("setting,value", [("IMAGE_MAX_FRAMES", 2), ("IMAGE_MAX_TOTAL_PIXELS", 32)])
def test_webp_animation_budget_precedes_native_decoder(image_store, monkeypatch, setting, value):
    from PIL import WebPImagePlugin
    data = image_bytes(format="WEBP", frames=3)
    monkeypatch.setattr(settings, setting, value)
    def unsafe_decoder(_data):
        raise AssertionError("native decoder reached before rejecting animation budget")
    monkeypatch.setattr(WebPImagePlugin._webp, "WebPAnimDecoder", unsafe_decoder)
    with pytest.raises(PayloadTooLargeError):
        image_store.save_bytes(data, 1, 0)
