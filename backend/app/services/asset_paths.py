"""题目图片引用的共享语法与上传根目录边界。"""

from __future__ import annotations

import re
from pathlib import Path

from app.services.backup_package import BackupPackageValidationError, validate_asset_path


class UnsafeImagePath(ValueError):
    """图片引用不是受控的上传目录内文件。"""


_WINDOWS_INVALID = re.compile(r'[<>:"|?*]')
_WINDOWS_DEVICE = re.compile(r"(?i)^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$")


def validate_image_reference(value: str) -> str:
    """保持原始引用，仅接受规范的 q/... 相对路径。"""

    try:
        path = validate_asset_path(value)
    except BackupPackageValidationError as exc:
        raise UnsafeImagePath("invalid image reference") from exc
    if any(
        _WINDOWS_INVALID.search(part)
        or _WINDOWS_DEVICE.fullmatch(part)
        or part.endswith((" ", "."))
        for part in path.parts
    ):
        raise UnsafeImagePath("invalid Windows image path component")
    return value


def resolve_image_path(upload_root: str | Path, reference: str) -> Path:
    """拒绝符号链接、越界和非规范路径；文件可以尚未创建。"""

    validate_image_reference(reference)
    root = Path(upload_root).resolve()
    current = root
    for part in reference.split("/"):
        current = current / part
        if current.is_symlink():
            raise UnsafeImagePath("image path contains a symlink")
    try:
        resolved = current.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise UnsafeImagePath("image path cannot be resolved") from exc
    if not resolved.is_relative_to(root):
        raise UnsafeImagePath("image path leaves upload root")
    return resolved


def existing_image_path(upload_root: str | Path, reference: str) -> Path | None:
    """供导出器使用：无效或不存在的历史引用绝不打开。"""

    try:
        resolved = resolve_image_path(upload_root, reference)
        return resolved if resolved.is_file() else None
    except (UnsafeImagePath, OSError, RuntimeError, ValueError):
        return None
