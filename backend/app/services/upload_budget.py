"""上传文件的有界分块读取。"""

from __future__ import annotations

from fastapi import UploadFile

from app.exceptions import PayloadTooLargeError


async def read_upload_limited(file: UploadFile, max_bytes: int) -> bytes:
    """至多读取 max_bytes + 1 字节，以便在分配整个文件前拒绝超限。"""
    if max_bytes <= 0:
        raise ValueError("max_bytes 必须为正数")
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = await file.read(min(1024 * 1024, max_bytes - size + 1))
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > max_bytes:
            raise PayloadTooLargeError(f"文件大小超过限制 ({max_bytes} 字节)")
        chunks.append(chunk)
