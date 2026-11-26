"""跨进程串行检查智能文档暂存预算；调用方在锁内完成实际写入。

这是同步文件 IO，异步 API 须将整个 ``with`` 工作函数放入 to_thread。
所有新增暂存图片（含裁图）均须通过这里；已有草稿不会被主动删除。
"""

from __future__ import annotations

from contextlib import contextmanager
import errno
import logging
import os
from pathlib import Path
import shutil
import stat
import time
from typing import Iterator
import uuid

from app.config import settings
from app.exceptions import BadRequestError


logger = logging.getLogger(__name__)
LOCK_TIMEOUT_SECONDS = 3.0
_MIB = 1024 * 1024


def _stat_without_links(path: Path):
    """拒绝符号链接和 Windows junction/reparse；允许删除竞态。"""
    try:
        result = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(result.st_mode) or (
        getattr(result, 'st_file_attributes', 0)
        & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
    ):
        raise BadRequestError('智能文档暂存路径不能包含符号链接或重解析点')
    return result


def _controlled_root() -> Path:
    # 不提前 resolve，以免把配置路径中的 symlink 隐藏掉。
    root = Path(settings.UPLOAD_DIR).absolute() / 'smart_doc'
    for path in reversed((root, *root.parents)):
        _stat_without_links(path)
    root.mkdir(parents=True, exist_ok=True)
    _stat_without_links(root)
    return root


@contextmanager
def _budget_lock(root: Path) -> Iterator[None]:
    lock_path = root / '.budget.lock'
    _stat_without_links(lock_path)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(lock_path, flags, 0o600)
    acquired = False
    try:
        _stat_without_links(lock_path)
        # Windows can lock a byte beyond EOF. Initialize only after admission,
        # otherwise a stale empty-size check can write through another owner.
        # Keep the fixed-offset lock file after release.
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise BadRequestError('智能文档暂存繁忙，请稍后重试') from exc
                time.sleep(min(0.025, max(0, deadline - time.monotonic())))
        if os.fstat(descriptor).st_size == 0:
            os.write(descriptor, b'\0')
        yield
    finally:
        try:
            if acquired:
                if os.name == 'nt':
                    import msvcrt
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def _directory_bytes(directory: Path) -> int:
    """未知/嵌套目录同样计数，权限/IO异常 fail closed，删除竞态可忽略。"""
    total = 0
    try:
        children = list(directory.iterdir())
    except FileNotFoundError:
        return 0
    for child in children:
        info = _stat_without_links(child)
        if info is None:
            continue
        if stat.S_ISDIR(info.st_mode):
            total += _directory_bytes(child)
        elif stat.S_ISREG(info.st_mode):
            total += info.st_size
        else:
            raise BadRequestError('智能文档暂存目录包含不支持的文件')
    return total


def discard_unpublished_session(session_id: str) -> None:
    """Caller must own a successfully staged session not yet sent to the API."""
    if uuid.UUID(session_id).hex != session_id:
        raise BadRequestError('智能文档会话标识无效')
    root = _controlled_root()
    directory = root / session_id
    with _budget_lock(root):
        current = _stat_without_links(directory)
        if current is None:
            return
        if not stat.S_ISDIR(current.st_mode):
            raise BadRequestError('智能文档暂存会话目录无效')
        _directory_bytes(directory)  # Reject nested links before recursive cleanup.
        shutil.rmtree(directory)


@contextmanager
def document_image_budget(
    session_id: str, added_bytes: int, *, new_session: bool = False,
) -> Iterator[Path]:
    """预算获准后 yield 会话目录；锁覆盖创建、全部写入及失败回滚。

    ``added_bytes`` 必须是已生成图片的准确字节总和。新会话在本函数中
    创建，写入异常会清理整份新目录。追加失败的业务回滚由调用方在
    with 内完成，不能删除或覆盖原件。锁文件本身不计入业务预算。
    """
    try:
        canonical = uuid.UUID(session_id).hex
    except (ValueError, TypeError, AttributeError) as exc:
        raise BadRequestError('智能文档会话标识无效') from exc
    if canonical != session_id:
        raise BadRequestError('智能文档会话标识无效')
    if type(added_bytes) is not int or added_bytes < 0:
        raise BadRequestError('智能文档新增图片大小无效')

    root = _controlled_root()
    directory = root / session_id
    with _budget_lock(root):
        _stat_without_links(root)
        current = _stat_without_links(directory)
        if new_session:
            if current is not None:
                raise BadRequestError('智能文档暂存会话已经存在')
        elif current is None or not stat.S_ISDIR(current.st_mode):
            raise BadRequestError('智能文档暂存会话不存在')

        total_bytes = 0
        session_bytes = 0
        sessions = 0
        for child in root.iterdir():
            if child.name == '.budget.lock':
                continue
            info = _stat_without_links(child)
            if info is None:
                continue
            if stat.S_ISDIR(info.st_mode):
                sessions += 1
                size = _directory_bytes(child)
            elif stat.S_ISREG(info.st_mode):
                size = info.st_size
            else:
                raise BadRequestError('智能文档暂存目录包含不支持的文件')
            total_bytes += size
            if child.name == session_id:
                session_bytes = size

        if total_bytes + added_bytes > settings.SMART_DOC_TEMP_MAX_MB * _MIB:
            raise BadRequestError('智能文档图片暂存总容量已达上限，请清理已失效草稿后重试')
        if session_bytes + added_bytes > settings.SMART_DOC_SESSION_MAX_MB * _MIB:
            raise BadRequestError('智能文档图片暂存单会话容量超过上限，请分批导入')
        if new_session and sessions + 1 > settings.SMART_DOC_TEMP_MAX_SESSIONS:
            raise BadRequestError('智能文档图片暂存会话数已达上限，请清理已失效草稿后重试')

        if new_session:
            directory.mkdir()
        try:
            yield directory
        except BaseException:
            if new_session:
                try:
                    shutil.rmtree(directory)
                except FileNotFoundError:
                    logger.debug('暂存会话已被并发清理')
                except OSError:
                    logger.warning('智能文档失败会话清理失败', exc_info=True)
            raise
