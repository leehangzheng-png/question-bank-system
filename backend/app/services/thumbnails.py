"""列表缩略图：按需生成、按引用寻址缓存。

为什么可以只拿「引用 + 尺寸」当缓存键：题库图片的文件名自带内容哈希
（`q/1234/1234_0_<hash>.png`），同一路径被另一张图覆盖时引用也会变。
缩略图放在 `UPLOAD_DIR` 之外（`THUMB_DIR`），是派生数据：不进备份包，删题时随图片一起清。

生成失败一律抛 `ThumbnailUnavailable`，由调用方回退原图——列表不能因为一张坏图变成 500。
"""
from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import BinaryIO

from PIL import Image, UnidentifiedImageError

from app.config import settings

logger = logging.getLogger(__name__)

#: 允许的缩略图边长（像素）。上限与前端 max-width 对齐，避免生成没人要的大图。
MIN_SIZE = 32
MAX_SIZE = 1024
#: WebP 质量：图表/截图在 82 上肉眼无损，体积约为原图 PNG 的 1/10。
QUALITY = 82


class ThumbnailUnavailable(Exception):
    """这张图没法生成缩略图（不是图片、已损坏、尺寸越界）。"""


def _safe_parts(reference: str) -> list[str]:
    parts = [part for part in reference.replace('\\', '/').split('/') if part not in ('', '.', '..')]
    if not parts:
        raise ThumbnailUnavailable('图片引用为空')
    return [''.join(ch if (ch.isalnum() or ch in '._-') else '_' for ch in part)[:64] for part in parts]


def thumb_path(reference: str, size: int) -> Path:
    """缩略图落地路径；同一引用 + 同一尺寸永远是同一个文件。"""
    parts = _safe_parts(reference)
    stem = Path(parts[-1]).stem[:48] or 'image'
    return settings.thumb_dir_path.joinpath(*parts[:-1], f'{stem}-{size}.webp')


def _marker(target: Path) -> Path:
    return target.with_suffix('.skip')


def _source_size(stream: BinaryIO) -> int | None:
    try:
        return os.fstat(stream.fileno()).st_size
    except (AttributeError, OSError, ValueError):
        return None


def ensure(reference: str, stream: BinaryIO, size: int) -> Path:
    """返回缩略图路径，需要时从 `stream` 生成（调用方负责关闭 stream）。

    两种「不划算」的情况直接判不可用并留下 .skip 标记，下次不再重算：
    原图本身就比目标尺寸小（放大了只会更糊更大），或生成的 WebP 反而比原图大。
    """
    if not MIN_SIZE <= size <= MAX_SIZE:
        raise ThumbnailUnavailable(f'缩略图尺寸越界: {size}')
    target = thumb_path(reference, size)
    if target.is_file() and target.stat().st_size > 0:
        return target
    if _marker(target).is_file():
        raise ThumbnailUnavailable('该图缩略图不划算，此前已跳过')
    target.parent.mkdir(parents=True, exist_ok=True)
    source_size = _source_size(stream)
    handle, temp_name = tempfile.mkstemp(dir=target.parent, suffix='.tmp')
    os.close(handle)
    try:
        with Image.open(stream) as image:
            # JPEG 可以按 1/2、1/4 解码，大图省下大量内存
            image.draft('RGB', (size * 2, size * 2))
            if max(image.size) <= size:
                Path(temp_name).unlink(missing_ok=True)
                _marker(target).touch()
                raise ThumbnailUnavailable(f'原图 {image.size} 不比目标 {size}px 大')
            image.thumbnail((size, size), Image.LANCZOS)
            if image.mode not in ('RGB', 'RGBA'):
                image = image.convert('RGBA')
            image.save(temp_name, format='WEBP', quality=QUALITY, method=4)
        produced = Path(temp_name).stat().st_size
        if source_size is not None and produced >= source_size:
            Path(temp_name).unlink(missing_ok=True)
            _marker(target).touch()
            raise ThumbnailUnavailable(f'缩略图 {produced} 不比原图 {source_size} 小')
        os.replace(temp_name, target)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        Path(temp_name).unlink(missing_ok=True)
        raise ThumbnailUnavailable(str(exc)) from exc
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise
    return target


def delete_for_reference(reference: str) -> int:
    """原图被回收后，把它各尺寸的缩略图一起删掉（返回删掉的文件数）。"""
    try:
        parts = _safe_parts(reference)
    except ThumbnailUnavailable:
        return 0
    stem = Path(parts[-1]).stem[:48] or 'image'
    folder = settings.thumb_dir_path.joinpath(*parts[:-1])
    removed = 0
    if not folder.is_dir():
        return 0
    for path in folder.glob(stem + '-*'):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            path.unlink()
            removed += 1
        except OSError as exc:
            logger.warning('删除缩略图失败: {} — {}', path, exc)
    try:
        folder.rmdir()  # 目录空了就顺手收掉，避免留下成千上万的空目录
    except OSError:
        pass
    return removed


def delete_for_question(question_id: int) -> int:
    """删除某道题目的全部缩略图缓存（整题清理时用）。"""
    root = settings.thumb_dir_path
    q_dir = root / 'q' / str(question_id)
    try:
        if q_dir.is_symlink() or not q_dir.resolve().is_relative_to(root.resolve()):
            return 0
    except OSError:
        return 0
    removed = 0
    if not q_dir.is_dir():
        return 0
    for path in q_dir.iterdir():
        if path.is_symlink() or not path.is_file():
            continue
        try:
            path.unlink()
            removed += 1
        except OSError as exc:
            logger.warning('删除缩略图失败: {} — {}', path, exc)
    try:
        q_dir.rmdir()
    except OSError as exc:
        logger.warning('缩略图目录尚未清空或无法移除: {} — {}', q_dir, exc)
    return removed
