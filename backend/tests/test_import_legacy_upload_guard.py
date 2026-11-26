"""IMP-14: 旧版 Office 不得通过扩展名或声明格式进入 OOXML 解析器。"""

from io import BytesIO
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from fastapi import UploadFile

from app.api import imports
from app.exceptions import BadRequestError
from app.services.smart_doc_parser import SmartDocParser


OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"legacy"


def _ooxml(part: str) -> bytes:
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(part, "<document/>")
    return stream.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,format", [
    ("old.xls", "auto"), ("old.xls", "xlsx"),
    ("old.doc", "auto"), ("old.doc", "docx"),
])
async def test_regular_preview_rejects_legacy_extension_even_with_new_format(
    filename, format, monkeypatch,
):
    preview = AsyncMock()
    monkeypatch.setattr(imports.import_service, "preview", preview)
    with pytest.raises(BadRequestError, match="另存为"):
        await imports.preview_import(
            file=UploadFile(filename=filename, file=BytesIO(OLE)),
            format=format, csv_encoding="auto", csv_delimiter="auto", current_user=None,
        )
    preview.assert_not_awaited()


@pytest.mark.asyncio
async def test_regular_confirm_rejects_legacy_extension_before_import(monkeypatch):
    confirm = AsyncMock()
    monkeypatch.setattr(imports.import_service, "confirm", confirm)
    with pytest.raises(BadRequestError, match="另存为"):
        await imports.confirm_import(
            file=UploadFile(filename="old.xls", file=BytesIO(OLE)),
            selected_tokens='["row_2"]', subject_id="", tag_ids="[]",
            format="xlsx", source_fingerprint="a" * 64,
            csv_encoding="auto", csv_delimiter="auto", current_user=None,
        )
    confirm.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,format", [
    ("renamed.xlsx", "xlsx"), ("renamed.docx", "docx"),
    ("renamed.csv", "csv"),
])
async def test_regular_preview_rejects_renamed_ole(filename, format, monkeypatch):
    preview = AsyncMock()
    monkeypatch.setattr(imports.import_service, "preview", preview)
    with pytest.raises(BadRequestError, match="旧版"):
        await imports.preview_import(
            file=UploadFile(filename=filename, file=BytesIO(OLE)),
            format=format, csv_encoding="auto", csv_delimiter="auto", current_user=None,
        )
    preview.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,content", [
    ("bad.xlsx", b"not an xlsx"),
    ("wrong.xlsx", _ooxml("word/document.xml")),
    ("prefixed.xlsx", b"arbitrary prefix" + _ooxml("xl/workbook.xml")),
    ("bad.docx", b"not a docx"),
    ("wrong.docx", _ooxml("xl/workbook.xml")),
    ("prefixed.docx", b"arbitrary prefix" + _ooxml("word/document.xml")),
])
async def test_regular_preview_rejects_invalid_ooxml(filename, content, monkeypatch):
    preview = AsyncMock()
    monkeypatch.setattr(imports.import_service, "preview", preview)
    with pytest.raises(BadRequestError, match="文件签名|内容"):
        await imports.preview_import(
            file=UploadFile(filename=filename, file=BytesIO(content)),
            format="auto", csv_encoding="auto", csv_delimiter="auto", current_user=None,
        )
    preview.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,content", [
    ("old.doc", OLE), ("renamed.docx", OLE),
    ("bad.docx", b"not a docx"), ("bad.pdf", b"not a pdf"),
])
async def test_smart_doc_upload_rejects_unsupported_bytes(filename, content, monkeypatch):
    parse = AsyncMock()
    monkeypatch.setattr(imports.smart_parse_service, "parse", parse)
    with pytest.raises(BadRequestError):
        await imports.smart_doc_import(
            UploadFile(filename=filename, file=BytesIO(content)), current_user=None,
        )
    parse.assert_not_awaited()


def test_smart_doc_parser_rejects_old_doc_directly(tmp_path):
    path = tmp_path / "old.doc"
    path.write_bytes(OLE)
    with pytest.raises(BadRequestError, match="另存为"):
        SmartDocParser().parse(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("route,filename,form", [
    ("/api/imports/preview?format=auto", "old.xls", None),
    ("/api/imports/preview?format=docx", "old.doc", None),
    ("/api/imports/confirm", "old.xls", {
        "selected_tokens": '["row_2"]', "format": "xlsx",
        "source_fingerprint": "a" * 64,
    }),
    ("/api/imports/smart-doc", "old.doc", None),
])
async def test_legacy_upload_http_returns_4xx_conversion_hint(
    client, auth_headers, route, filename, form,
):
    response = await client.post(
        route, files={"file": (filename, OLE)}, data=form, headers=auth_headers,
    )
    assert 400 <= response.status_code < 500
    assert "另存为" in str(response.json())
