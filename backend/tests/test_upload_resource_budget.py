"""IMP-15: 上传入口在读取时限额，避免先把超大文件完整载入内存。"""

import asyncio
from io import BytesIO
from unittest.mock import AsyncMock
from zipfile import ZIP_DEFLATED, ZipFile

import fitz
from tests.image_fixtures import make_image

import pytest
from fastapi import UploadFile

from app.api import images, imports
from app.config import settings
from app.exceptions import PayloadTooLargeError, ValidationError
from app.services.upload_budget import read_upload_limited
from app.services.upload_format import validate_import_upload, validate_smart_doc_upload
from app.services.smart_doc_parser import SmartDocParser
from app.services.import_service import ImportService
from app.services.image_service import ImageService


@pytest.mark.asyncio
async def test_limited_reader_accepts_exact_limit_and_rejects_one_extra_byte():
    exact = UploadFile(file=BytesIO(b"abcd"), filename="sample.csv")
    assert await read_upload_limited(exact, 4) == b"abcd"
    extra = UploadFile(file=BytesIO(b"abcde"), filename="sample.csv")
    with pytest.raises(PayloadTooLargeError):
        await read_upload_limited(extra, 4)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["preview", "confirm"])
async def test_regular_import_rejects_oversize_before_parser_and_tempfile(
    monkeypatch, entry,
):
    monkeypatch.setattr(imports.import_service, "MAX_FILE_SIZE", 4)
    parser = AsyncMock()
    monkeypatch.setattr(imports.import_service, entry, parser)
    upload = UploadFile(file=BytesIO(b"12345"), filename="sample.csv")
    with pytest.raises(PayloadTooLargeError):
        if entry == "preview":
            await imports.preview_import(upload, "csv", "auto", "auto", None)
        else:
            await imports.confirm_import(
                upload, '["row_2"]', "", "[]", "csv", "a" * 64,
                "auto", "auto", None,
            )
    parser.assert_not_awaited()


@pytest.mark.asyncio
async def test_smart_doc_rejects_oversize_before_parse(monkeypatch):
    monkeypatch.setattr(settings, "SMART_DOC_MAX_UPLOAD_MB", 1)
    parse = AsyncMock()
    monkeypatch.setattr(imports.smart_parse_service, "parse", parse)
    upload = UploadFile(file=BytesIO(b"%PDF-" + b"x" * (1024 * 1024)), filename="sample.pdf")
    with pytest.raises(PayloadTooLargeError):
        await imports.smart_doc_import(upload, None)
    parse.assert_not_awaited()


@pytest.mark.asyncio
async def test_import_http_oversize_is_413(client, auth_headers, monkeypatch):
    monkeypatch.setattr(imports.import_service, "MAX_FILE_SIZE", 4)
    response = await client.post(
        "/api/imports/preview", files={"file": ("sample.csv", b"12345")},
        headers=auth_headers,
    )
    assert response.status_code == 413


@pytest.mark.asyncio
async def test_image_upload_rejects_oversize_before_save(monkeypatch):
    monkeypatch.setattr(images, "MAX_UPLOAD_SIZE", 4)
    save = AsyncMock()
    monkeypatch.setattr(images.image_service, "save_bytes", save)
    with pytest.raises(PayloadTooLargeError):
        await images.upload_image(
            1, UploadFile(file=BytesIO(b"12345"), filename="sample.png"), 0, None,
        )
    save.assert_not_called()


def _zip_with_part(part: str, payload: bytes) -> bytes:
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(part, payload)
    return stream.getvalue()


@pytest.mark.parametrize("filename,part,smart", [
    ("sample.xlsx", "xl/workbook.xml", False),
    ("sample.docx", "word/document.xml", True),
])
def test_compressed_office_upload_rejects_excess_unpacked_bytes(
    monkeypatch, filename, part, smart,
):
    monkeypatch.setattr(settings, "IMPORT_MAX_UNPACKED_MB", 1)
    content = _zip_with_part(part, b"x" * (1024 * 1024 + 1))
    with pytest.raises(PayloadTooLargeError):
        if smart:
            validate_smart_doc_upload(filename, content)
        else:
            validate_import_upload(filename, content, "auto")


def test_office_upload_rejects_too_many_zip_entries(monkeypatch):
    monkeypatch.setattr(settings, "IMPORT_MAX_ARCHIVE_ENTRIES", 1)
    content = _zip_with_part("xl/workbook.xml", b"<workbook/>")
    with pytest.raises(PayloadTooLargeError):
        validate_import_upload("sample.xlsx", content, "auto")


def test_smart_pdf_rejects_too_many_pages_before_extraction(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SMART_DOC_MAX_PAGES", 1)
    path = tmp_path / "many-pages.pdf"
    document = fitz.open()
    document.new_page()
    document.new_page()
    document.save(str(path))
    document.close()
    with pytest.raises(ValidationError, match="页数"):
        SmartDocParser()._parse_pdf(path)


@pytest.mark.asyncio
async def test_confirm_service_itself_checks_file_size_before_backup(tmp_path):
    source = tmp_path / "sample.csv"
    source.write_bytes(b"12345")
    service = ImportService()
    service.MAX_FILE_SIZE = 4
    with pytest.raises(PayloadTooLargeError):
        await service.confirm(source, "csv", ["row_2"])


@pytest.mark.asyncio
async def test_parallel_same_seq_image_uploads_keep_distinct_paths(tmp_path, monkeypatch):
    monkeypatch.setattr("time.time", lambda: 1234.0)
    service = ImageService()
    service._upload_root = tmp_path
    first = make_image(color="red")
    second = make_image(color="blue")
    paths = await asyncio.gather(
        asyncio.to_thread(service.save_bytes, first, 1, 0),
        asyncio.to_thread(service.save_bytes, second, 1, 0),
    )
    assert paths[0] != paths[1]
    assert (tmp_path / paths[0]).read_bytes() == first
    assert (tmp_path / paths[1]).read_bytes() == second
