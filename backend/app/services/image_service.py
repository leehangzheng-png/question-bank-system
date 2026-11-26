"""图片服务 — 上传、删除、URL 生成、占位符替换。

命名规则: {question_id}_{seq}_{asset_id}.{ext}
存储路径: uploads/q/{question_id}/
"""

from __future__ import annotations

import asyncio
import re
from uuid import uuid4
from pathlib import Path
from typing import BinaryIO, Callable

from loguru import logger

from app.config import settings
from app.exceptions import BadRequestError
from app.services.asset_paths import UnsafeImagePath, resolve_image_path
from app.services.image_validation import read_image_limited, validate_image
from app.services import thumbnails

# 常见图片格式的 magic bytes 签名
IMAGE_MAGIC_BYTES: dict[bytes, str] = {
    b"\x89PNG\r\n\x1a\n": "png",
    b"\xff\xd8\xff": "jpg",
    b"GIF87a": "gif",
    b"GIF89a": "gif",
    b"RIFF": "webp",   # 需进一步检查 WEBP 标识
}

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def validate_image_bytes(data: bytes) -> str | None:
    """校验字节内容的 magic bytes 是否为允许的图片格式。

    Args:
        data: 文件内容字节。

    Returns:
        检测到的格式（如 "png"），如果不是已知图片格式则返回 None。
    """
    header = data[:16]
    if len(header) < 4:
        return None

    for magic, fmt in IMAGE_MAGIC_BYTES.items():
        if header.startswith(magic):
            # RIFF 容器需确认是 WEBP（排除 WAV/AVI 等）
            if magic == b"RIFF" and header[8:12] != b"WEBP":
                continue
            return fmt

    # BMP 检查
    if header[:2] == b"BM":
        return "bmp"

    return None


def validate_image_magic(file: BinaryIO) -> str | None:
    """校验上传文件流的 magic bytes 是否为允许的图片格式。"""
    file.seek(0)
    header = file.read(16)
    file.seek(0)
    return validate_image_bytes(header)


class ImageService:
    """题目图片管理服务。"""

    UPLOAD_SUBDIR: str = "q"

    @classmethod
    def byte_asset_path(cls, question_id: int, seq: int, fmt: str, asset_id: str) -> str:
        """为可补偿的导入图片生成确定且不与其他请求冲突的路径。"""
        if not re.fullmatch(r"[0-9a-f]{32}", asset_id):
            raise ValueError("asset_id 必须是 32 位十六进制标识")
        return f"{cls.UPLOAD_SUBDIR}/{question_id}/{question_id}_{seq}_{asset_id}.{fmt}"

    def __init__(self) -> None:
        self._upload_root: Path = settings.upload_dir_path

    # ----------------------------------------------------------------
    # 保存
    # ----------------------------------------------------------------

    def save(
        self,
        file: BinaryIO,
        question_id: int,
        seq: int,
        original_filename: str = "image.png",
    ) -> str:
        """保存上传的图片并返回相对路径。

        Args:
            file: 上传的文件流。
            question_id: 题目 ID。
            seq: 图片序号（对应 content 中 {{img:N}} 的 N）。
            original_filename: 原始文件名（保留兼容参数，实际扩展名由内容确定）。

        Returns:
            相对路径，如 "q/1/1_0_{asset_id}.png"。
        """
        data = read_image_limited(file)
        return self.save_bytes(data, question_id, seq, ext=Path(original_filename).suffix)

    def _write_asset(self, relative: Path, write: Callable[[BinaryIO], None]) -> str:
        destination = self._upload_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        created = False
        try:
            with destination.open("xb") as output:
                created = True
                write(output)
        except BaseException:
            # Exclusive open prevents overwriting; compensate only our own file.
            if created:
                try:
                    destination.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("图片写入失败后的文件清理失败: {}", exc)
            raise
        return relative.as_posix()

    def save_bytes(
        self,
        data: bytes,
        question_id: int,
        seq: int,
        ext: str = ".png",
        asset_id: str | None = None,
    ) -> str:
        """保存原始字节数据为图片文件。

        Args:
            data: 图片字节数据（写入前完整解码及校验资源预算）。
            question_id: 题目 ID。
            seq: 图片序号。
            ext: 扩展名。

        Returns:
            相对路径。

        Raises:
            BadRequestError: 图片格式无效或内容损坏。
            PayloadTooLargeError: 字节、像素或帧数超出预算。
        """
        detected = validate_image(data)

        # Keep explicit IDs for exact import compensation; ordinary uploads
        # receive the same unique naming and exclusive-write guarantees.
        if asset_id is None:
            asset_id = uuid4().hex
        relative = Path(self.byte_asset_path(question_id, seq, detected, asset_id))
        return self._write_asset(relative, lambda output: output.write(data))

    async def save_bytes_tracked(
        self, data: bytes, question_id: int, seq: int, attempted_paths: list[str]
    ) -> str:
        """异步保存唯一图片，并在写入前登记可精确补偿的路径。"""
        detected = validate_image_bytes(data)
        if detected is None:
            raise BadRequestError("图片格式无效")
        asset_id = uuid4().hex
        attempted_paths.append(self.byte_asset_path(question_id, seq, detected, asset_id))
        write_task = asyncio.create_task(asyncio.to_thread(
            self.save_bytes,
            data=data,
            question_id=question_id,
            seq=seq,
            ext=".png",
            asset_id=asset_id,
        ))
        try:
            return await asyncio.shield(write_task)
        except asyncio.CancelledError:
            # to_thread 不会随请求取消而停止；等写盘结束后外层才能安全补偿。
            while not write_task.done():
                try:
                    await asyncio.shield(write_task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            try:
                write_task.result()
            except Exception as exc:
                logger.warning("取消导入时图片线程写入失败: {}", exc)
            raise

    # ----------------------------------------------------------------
    # 删除
    # ----------------------------------------------------------------

    def delete(self, relative_path: str) -> bool:
        """删除单个图片文件。

        Args:
            relative_path: 图片相对路径，如 "q/1/img_0_xxx.png"。

        Returns:
            是否成功删除（文件不存在也返回 True）。

        Raises:
            ValueError: 路径越出上传目录（防路径穿越）。
        """
        try:
            full = resolve_image_path(self._upload_root, relative_path)
        except UnsafeImagePath as exc:
            raise BadRequestError("非法文件路径") from exc
        if full.is_file():
            full.unlink()
        # 原图回收后，派生的列表缩略图不该继续占地方（失败不影响回收本身）
        try:
            thumbnails.delete_for_reference(relative_path)
        except OSError as exc:
            logger.warning("删除缩略图失败: {} — {}", relative_path, exc)
        return True

    def cleanup_unreferenced(self, referenced_paths: set[str]) -> int:
        """删除 uploads/q/ 下未被任何题目引用的图片文件。

        Args:
            referenced_paths: 所有题目 images 字段中引用的相对路径集合。

        Returns:
            删除的文件数量。
        """
        upload_root = self._upload_root.resolve()
        q_root = upload_root / self.UPLOAD_SUBDIR
        if q_root.is_symlink() or not q_root.exists():
            return 0

        removed = 0
        for q_dir in q_root.iterdir():
            if q_dir.is_symlink() or not q_dir.is_dir():
                continue
            for f in q_dir.iterdir():
                if f.is_symlink() or not f.is_file():
                    continue
                rel = f"{self.UPLOAD_SUBDIR}/{q_dir.name}/{f.name}"
                if rel not in referenced_paths:
                    try:
                        resolve_image_path(upload_root, rel).unlink()
                        removed += 1
                    except (UnsafeImagePath, OSError) as exc:
                        logger.warning("清理未引用图片失败: {} — {}", f, exc)
        return removed

    def delete_by_question(self, question_id: int) -> int:
        """删除某道题目的所有图片。

        Args:
            question_id: 题目 ID。

        Returns:
            删除的文件数量。
        """
        upload_root = self._upload_root.resolve()
        q_root = upload_root / self.UPLOAD_SUBDIR
        q_dir = q_root / str(question_id)
        if (
            q_root.is_symlink()
            or q_dir.is_symlink()
            or not q_dir.resolve().is_relative_to(upload_root)
        ):
            return 0
        count = 0
        if q_dir.exists():
            for f in q_dir.iterdir():
                if f.is_symlink() or not f.is_file():
                    continue
                try:
                    resolve_image_path(
                        upload_root,
                        f"{self.UPLOAD_SUBDIR}/{question_id}/{f.name}",
                    ).unlink()
                    count += 1
                except (UnsafeImagePath, OSError) as exc:
                    logger.warning("删除图片失败: {} — {}", f, exc)
            # 尝试删除空目录
            try:
                q_dir.rmdir()
            except OSError as exc:
                logger.warning("题目图片目录尚未清空或无法移除: {} — {}", q_dir, exc)
        # 原图没了，派生的列表缩略图也不该留着（失败不影响删题）
        try:
            thumbnails.delete_for_question(question_id)
        except OSError as exc:
            logger.warning("删除缩略图失败: question_id={} — {}", question_id, exc)
        return count

    # ----------------------------------------------------------------
    # URL 生成
    # ----------------------------------------------------------------

    @staticmethod
    def get_url(relative_path: str | None) -> str | None:
        """获取图片的访问 URL。

        Args:
            relative_path: 图片相对路径。

        Returns:
            完整 URL 路径，如 "/uploads/q/1/img_0_xxx.png"。
        """
        if not relative_path:
            return None
        return f"/uploads/{relative_path}"

    # ----------------------------------------------------------------
    # 占位符替换
    # ----------------------------------------------------------------

    @classmethod
    def replace_placeholders(cls, content: str, images: list[str]) -> str:
        """将 content 中的 {{img:N}} 替换为图片 URL。

        Args:
            content: 题目内容文本。
            images: 图片路径列表。

        Returns:
            替换后的内容。
        """
        result = content
        for i, img_path in enumerate(images):
            placeholder = f"{{{{img:{i}}}}}"
            url = cls.get_url(img_path) or ""
            result = result.replace(placeholder, url)
        return result

    @classmethod
    def extract_placeholder_indices(cls, content: str) -> list[int]:
        """提取 content 中所有 {{img:N}} 占位符的索引。

        Args:
            content: 题目内容文本。

        Returns:
            索引列表，如 [0, 2]。
        """
        import re
        matches = re.findall(r"\{\{img:(\d+)\}\}", content)
        return [int(m) for m in matches]


# 全局单例
image_service = ImageService()
