"""CSV 手选解析参数须从预览原样带到确认。"""

from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from fastapi import UploadFile

from app.api import imports


@pytest.mark.asyncio
async def test_csv_options_reach_preview_and_confirm(monkeypatch):
    preview = AsyncMock(return_value={
        "filename": "sample.csv", "format": "csv", "total_count": 1,
        "source_fingerprint": "a" * 64,
        "items": [], "duplicate_count": 0, "duplicates": [],
        "parse_error_count": 0, "parse_errors": [],
    })
    confirm = AsyncMock(return_value={
        "import_id": 1, "filename": "sample.csv", "format": "csv",
        "total": 1, "success": 1, "fail": 0, "duplicates_skipped": 0,
        "errors": [],
    })
    monkeypatch.setattr(imports.import_service, "preview", preview)
    monkeypatch.setattr(imports.import_service, "confirm", confirm)

    await imports.preview_import(
        file=UploadFile(filename="sample.csv", file=BytesIO(b"content;answer\nQ;A\n")),
        format="csv", csv_encoding="gbk", csv_delimiter=";", current_user=None,
    )
    assert preview.await_args.args[1] == "csv"
    assert preview.await_args.kwargs == {"csv_encoding": "gbk", "csv_delimiter": ";"}

    await imports.confirm_import(
        file=UploadFile(filename="sample.csv", file=BytesIO(b"content;answer\nQ;A\n")),
        selected_tokens='["row_2"]', subject_id="", tag_ids="[]", format="csv",
        source_fingerprint="a" * 64,
        csv_encoding="gbk", csv_delimiter=";", current_user=None,
    )
    assert confirm.await_args.kwargs["csv_encoding"] == "gbk"
    assert confirm.await_args.kwargs["csv_delimiter"] == ";"
    assert confirm.await_args.kwargs["expected_source_fingerprint"] == "a" * 64


@pytest.mark.asyncio
async def test_http_confirm_requires_preview_fingerprint(client, auth_headers, monkeypatch):
    confirm = AsyncMock(return_value={
        "import_id": 1, "filename": "sample.csv", "format": "csv",
        "total": 1, "success": 1, "fail": 0, "duplicates_skipped": 0,
        "errors": [],
    })
    monkeypatch.setattr(imports.import_service, "confirm", confirm)
    upload = {"file": ("sample.csv", b"content,answer\nQ,A\n", "text/csv")}
    data = {"selected_tokens": '["row_2"]', "format": "csv"}

    missing = await client.post("/api/imports/confirm", files=upload, data=data, headers=auth_headers)
    assert missing.status_code == 422
    assert confirm.await_count == 0

    accepted = await client.post(
        "/api/imports/confirm", files=upload,
        data={**data, "source_fingerprint": "a" * 64}, headers=auth_headers,
    )
    assert accepted.status_code == 200
    assert confirm.await_args.kwargs["expected_source_fingerprint"] == "a" * 64
