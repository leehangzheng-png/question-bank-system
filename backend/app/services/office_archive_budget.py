"""Bound and verify OOXML central directories without creating ZipInfo objects."""
from __future__ import annotations

import struct

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError


def validate_office_archive(content: bytes) -> set[str]:
    """Return member names after bounded metadata/expanded-size preflight.

    Multi-disk and ZIP64 directories are explicitly unsupported. Ordinary
    OOXML archives under the upload budget do not require those extensions.
    """
    def invalid(message: str = "Office 压缩包中央目录损坏") -> None:
        raise BadRequestError(message)

    end = content.rfind(b"PK\x05\x06", max(0, len(content) - 65557))
    if end < 0 or end + 22 > len(content):
        invalid()
    disk, directory_disk, disk_count, declared_count, size, offset, comment = (
        struct.unpack_from("<4H2IH", content, end + 4)
    )
    if end + 22 + comment != len(content):
        invalid()
    if disk or directory_disk or disk_count != declared_count:
        invalid("不支持多卷 Office 压缩包或目录计数不一致")
    if (declared_count == 0xFFFF or size == 0xFFFFFFFF or offset == 0xFFFFFFFF
            or content[end - 20:end - 16] == b"PK\x06\x07"):
        invalid("不支持 ZIP64 Office 压缩包；请另存为普通 .docx / .xlsx")
    if declared_count > settings.IMPORT_MAX_ARCHIVE_ENTRIES:
        raise PayloadTooLargeError("Office 压缩包条目数量超过限制")
    if size > settings.IMPORT_MAX_ARCHIVE_METADATA_MB * 1024 * 1024:
        raise PayloadTooLargeError("Office 压缩包目录元数据超过限制")
    if offset + size != end:
        invalid()

    cursor = offset
    actual_count = 0
    unpacked = 0
    names: set[str] = set()
    while cursor < end:
        if cursor + 46 > end or content[cursor:cursor + 4] != b"PK\x01\x02":
            invalid()
        flags = struct.unpack_from("<H", content, cursor + 8)[0]
        compressed, expanded = struct.unpack_from("<2I", content, cursor + 20)
        name_size, extra_size, comment_size, member_disk = struct.unpack_from(
            "<4H", content, cursor + 28,
        )
        local = struct.unpack_from("<I", content, cursor + 42)[0]
        if member_disk or 0xFFFFFFFF in (compressed, expanded, local):
            invalid("不支持 ZIP64 或多卷 Office 压缩包条目")
        next_cursor = cursor + 46 + name_size + extra_size + comment_size
        if next_cursor > end:
            invalid()
        actual_count += 1
        if actual_count > settings.IMPORT_MAX_ARCHIVE_ENTRIES:
            raise PayloadTooLargeError("Office 压缩包条目数量超过限制")
        unpacked += expanded
        if unpacked > settings.IMPORT_MAX_UNPACKED_MB * 1024 * 1024:
            raise PayloadTooLargeError("Office 压缩包展开大小超过限制")
        if local + 30 > offset or content[local:local + 4] != b"PK\x03\x04":
            invalid()
        local_name, local_extra = struct.unpack_from("<2H", content, local + 26)
        if local + 30 + local_name + local_extra + compressed > offset:
            invalid()
        try:
            name = content[cursor + 46:cursor + 46 + name_size].decode(
                "utf-8" if flags & 0x800 else "cp437",
            )
        except UnicodeDecodeError as exc:
            raise BadRequestError("Office 压缩包条目名称编码无效") from exc
        names.add(name)
        cursor = next_cursor
    if actual_count != declared_count:
        invalid("Office 压缩包目录计数不一致")
    return names
