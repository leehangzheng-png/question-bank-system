"""上传文件的扩展名、声明格式及文件签名校验。"""

from __future__ import annotations

from pathlib import Path
from io import BytesIO
import olefile

from app.exceptions import BadRequestError
from app.services.office_archive_budget import validate_office_archive


_FORMATS = {
    ".csv": "csv", ".xlsx": "xlsx", ".json": "json",
    ".jsonl": "json", ".docx": "docx",
}
_OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _validate_bytes(content: bytes, kind: str) -> None:
    if content.startswith(_OLE_SIGNATURE):
        raise BadRequestError(
            "检测到旧版二进制 Office 文件；请用 Office 另存为 .xlsx / .docx 后重新导入"
        )
    if kind in ("xlsx", "docx"):
        # zipfile 接受任意前缀的自解压 ZIP；OOXML 必须从本地文件头开始。
        if not content.startswith(b"PK\x03\x04"):
            raise BadRequestError(f".{kind} 文件签名无效；请确认文件内容与扩展名一致")
        required = "xl/workbook.xml" if kind == "xlsx" else "word/document.xml"
        names = validate_office_archive(content)
        if "[Content_Types].xml" not in names or required not in names:
            raise BadRequestError(f".{kind} 文件内容与扩展名不一致")
    elif kind == "pdf" and not content.startswith(b"%PDF-"):
        raise BadRequestError(".pdf 文件签名无效；请确认文件内容与扩展名一致")


def validate_import_upload(filename: str, content: bytes, requested_format: str) -> str:
    """校验普通导入文件，返回与扩展名匹配的规范格式。"""
    suffix = Path(filename).suffix.lower()
    if suffix in (".doc", ".xls"):
        raise BadRequestError(
            f"不支持旧版 {suffix} 格式；请用 Office 另存为 .xlsx / .docx 后重新导入"
        )
    kind = _FORMATS.get(suffix)
    if kind is None:
        raise BadRequestError("不支持的文件扩展名；仅支持 .csv / .xlsx / .json / .jsonl / .docx")
    requested = (requested_format or "auto").lower()
    if requested not in ("auto", kind):
        raise BadRequestError(f"声明格式 {requested} 与文件扩展名 {suffix} 不一致")
    _validate_bytes(content, kind)
    return kind


def validate_smart_doc_upload(filename: str, content: bytes) -> str:
    """校验智能文档上传，返回规范格式。"""
    suffix = Path(filename).suffix.lower()
    if suffix == ".doc":
        validate_legacy_word(content)
        return 'doc'
    if suffix not in (".docx", ".pdf"):
        raise BadRequestError(f"不支持的格式: {suffix}，仅支持 .docx / .pdf")
    kind = suffix[1:]
    _validate_bytes(content, kind)
    return kind


def validate_legacy_word(content: bytes) -> None:
    """An OLE signature alone also admits Excel and arbitrary compound files."""
    valid = False
    if content.startswith(_OLE_SIGNATURE):
        try:
            with olefile.OleFileIO(BytesIO(content), raise_defects=olefile.DEFECT_INCORRECT) as container:
                if container.exists('WordDocument') and container.get_size('WordDocument') >= 32:
                    with container.openstream('WordDocument') as stream:
                        valid = stream.read(2) == b'\xec\xa5'
        except (OSError, ValueError, IndexError, KeyError, RecursionError):
            valid = False
    if not valid:
        raise BadRequestError('旧DOC文件内容无效或不是Word文档；请用Office另存为.docx后重新导入')
