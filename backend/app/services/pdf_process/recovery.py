"""Recover private PDF files only after their recorded owner has exited."""
from itertools import islice
import os
from pathlib import Path
import shutil
import sys
import tempfile

from loguru import logger
from pydantic import Field, ValidationError
from app.exceptions import ValidationError as AppValidationError

from app.services.export_tasks.files import check_path
from app.services.export_tasks.runtime import atomic_write, platform_api, process_identity
from .contracts import Message, PdfReady


class Owner(Message):
    parent_pid: int = Field(gt=0)
    parent_identity: str = Field(min_length=1, max_length=256)
    token: str = Field(pattern=r'^[a-f0-9]{32}$')
    spawning: bool = False
    child: PdfReady | None = None


def write_owner(directory, token, *, spawning=False, child=None):
    owner = Owner(parent_pid=os.getpid(), parent_identity=process_identity(os.getpid()),
                  token=token, spawning=spawning, child=child)
    atomic_write(directory / 'owner.json', owner.model_dump_json().encode('utf-8'))


def open_identity(pid, identity):
    api = platform_api()
    process = (api.WindowsProcess.open(pid, can_terminate=False) if sys.platform == 'win32'
               else api.LinuxProcess.open(pid, expected_identity=identity))
    if process is not None and process.identity != identity:
        process.close()
        return None
    return process


def recover_stale_directories(temp_root=None):
    """A missing/ambiguous marker is retained; never kill from a bare PID."""
    base = Path(temp_root or tempfile.gettempdir()).resolve()
    recovered = 0
    # Bound startup scanning, including unrelated files in the OS temp root.
    for directory in islice(base.iterdir(), 10000):
        if not directory.name.startswith('qbank-pdf-'):
            continue
        try:
            check_path(directory)
            marker = check_path(directory / 'owner.json')
            if not marker.is_file() or marker.stat().st_size > 16384:
                continue
            owner = Owner.model_validate_json(marker.read_bytes())
            parent = open_identity(owner.parent_pid, owner.parent_identity)
            if parent is not None:
                try:
                    if parent.alive():
                        continue
                finally:
                    parent.close()
            if owner.spawning and owner.child is None:
                # A parent crash during CreateProcess has no confirmed child
                # identity. Parent-death guards stop it, but files stay closed.
                logger.warning('PDF启动中断目录缺少子进程身份，保留待核验')
                continue
            if owner.child is not None:
                if owner.child.token != owner.token:
                    raise ValueError('PDF owner token mismatch')
                child = open_identity(owner.child.pid, owner.child.created_identity)
                if child is not None:
                    try:
                        if child.alive():
                            # Recovery never guesses at a surviving process.
                            logger.warning('PDF旧工作进程尚未退出，保留其临时目录')
                            continue
                    finally:
                        child.close()
            shutil.rmtree(check_path(directory))
            recovered += 1
            if recovered >= 64:
                break
        except FileNotFoundError:
            continue  # Another startup may have finished this confirmed directory.
        except (OSError, RuntimeError, ValueError, ValidationError, AppValidationError) as exc:
            logger.warning('PDF旧临时目录未能安全恢复，保留待重试：{}', type(exc).__name__)
    return recovered
