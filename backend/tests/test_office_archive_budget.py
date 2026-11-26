"""Bound OOXML metadata before allocating one object per archive entry."""
import struct
import tracemalloc
from io import BytesIO
from zipfile import ZIP_STORED, ZipFile

import pytest

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.upload_format import validate_import_upload, validate_smart_doc_upload


def office_archive(entries):
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
        for index in range(entries):
            archive.writestr(f"empty/{index}", b"")
    return stream.getvalue()


def test_many_empty_entries_rejected_without_unbounded_metadata_allocation(monkeypatch):
    monkeypatch.setattr(settings, "IMPORT_MAX_ARCHIVE_ENTRIES", 5000)
    content = office_archive(12000)
    tracemalloc.start()
    try:
        with pytest.raises(PayloadTooLargeError):
            validate_smart_doc_upload("sample.docx", content)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    # Input already exists before tracing. Rejection must not allocate thousands
    # of ZipInfo objects; 2 MiB leaves ample room for bounded metadata parsing.
    assert peak < 2 * 1024 * 1024


def test_falsified_directory_count_cannot_hide_excess_entries(monkeypatch):
    monkeypatch.setattr(settings, "IMPORT_MAX_ARCHIVE_ENTRIES", 10)
    content = bytearray(office_archive(100))
    end = content.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", content, end + 8, 2, 2)
    with pytest.raises(PayloadTooLargeError):
        validate_smart_doc_upload("sample.docx", bytes(content))


@pytest.mark.parametrize("offset,value", [(4, 1), (6, 1), (8, 1), (16, 0)])
def test_inconsistent_directory_metadata_is_rejected(offset, value):
    content = bytearray(office_archive(0))
    end = content.rfind(b"PK\x05\x06")
    fmt = "<I" if offset == 16 else "<H"
    struct.pack_into(fmt, content, end + offset, value)
    with pytest.raises(BadRequestError):
        validate_smart_doc_upload("sample.docx", bytes(content))


def test_normal_archive_with_comment_is_accepted():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
        archive.comment = b"ordinary budget comment"
    assert validate_smart_doc_upload("sample.docx", stream.getvalue()) == "docx"


@pytest.mark.parametrize("zip64_part", ["directory_count", "member_size"])
def test_zip64_metadata_is_explicitly_rejected(zip64_part):
    content = bytearray(office_archive(0))
    if zip64_part == "directory_count":
        end = content.rfind(b"PK\x05\x06")
        struct.pack_into("<HH", content, end + 8, 0xFFFF, 0xFFFF)
    else:
        central = content.find(b"PK\x01\x02")
        struct.pack_into("<I", content, central + 24, 0xFFFFFFFF)
    with pytest.raises(BadRequestError, match="ZIP64"):
        validate_smart_doc_upload("sample.docx", bytes(content))


def test_large_central_metadata_rejected_even_with_few_empty_members(monkeypatch):
    monkeypatch.setattr(settings, "IMPORT_MAX_ARCHIVE_METADATA_MB", 1)
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
        for index in range(20):
            archive.writestr("n" * 60000 + str(index), b"")
    with pytest.raises(PayloadTooLargeError, match="元数据"):
        validate_smart_doc_upload("sample.docx", stream.getvalue())
