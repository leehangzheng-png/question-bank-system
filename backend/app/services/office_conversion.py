"""Owned, bounded Windows legacy Word conversion through an isolated LibreOffice."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

from loguru import logger
from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError, ServiceUnavailableError
from app.services.upload_format import validate_legacy_word, validate_smart_doc_upload

_SLOT = threading.BoundedSemaphore(1)
_LOCAL = threading.local()
_WORKER = Path(__file__).with_name('office_conversion_worker.py')
_DEFAULT = Path(__file__).resolve().parents[2]/'.runtime/office/LibreOffice/program/soffice.com'
_PROFILE = '''<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting">
<prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update">
<prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>
</oor:items>'''


class OfficeRuntimeSafetyError(ServiceUnavailableError):
    """Retain the slot and private directory when native exit is unconfirmed."""


def engine_available() -> bool:
    """本机是否已装好旧 DOC 转换引擎（tools/setup_office_runtime.ps1）。

    与 resolve_engine 用同一判据，供调用方在进入渲染流程前先判断能力。
    """
    candidate = Path(settings.OFFICE_CONVERTER_PATH) if settings.OFFICE_CONVERTER_PATH else _DEFAULT
    return sys.platform == 'win32' and candidate.is_absolute() and candidate.is_file()


def resolve_engine():
    if not engine_available():
        raise BadRequestError('本机旧DOC转换引擎不可用；请运行tools/setup_office_runtime.ps1，或另存为.docx后导入')
    candidate = Path(settings.OFFICE_CONVERTER_PATH) if settings.OFFICE_CONVERTER_PATH else _DEFAULT
    return candidate.resolve()


def run_office(engine,work,timeout,*,worker=None,extra_args=()):
    from app.services.export_tasks.runtime_windows import WindowsJob, WindowsProcess
    job = process = None
    try:
        job = WindowsJob(settings.OFFICE_CONVERT_MEMORY_MB*1024**2,max_processes=4)
        environment = {key:os.environ[key] for key in (
            'SystemRoot','WINDIR','PATH','COMSPEC','USERPROFILE','APPDATA','LOCALAPPDATA') if key in os.environ}
        environment.update(TMP=str(work),TEMP=str(work),TMPDIR=str(work),PYTHONUTF8='1')
        process = subprocess.Popen([sys._base_executable,'-I','-S',str(worker or _WORKER),str(work),str(engine),
            *map(str,extra_args)],
            stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,env=environment)
        handle = WindowsProcess.open(process.pid)
        if handle is None:
            raise BadRequestError('旧DOC转换进程未启动，请另存为.docx后重试')
        try:
            job.attach(handle)
        finally:
            handle.close()
        process.stdin.write(b'G')
        process.stdin.close()
        if process.wait(timeout=timeout) != 0:
            raise BadRequestError('旧DOC转换失败，请另存为.docx后重试')
    finally:
        cleanup_error = False
        if job is not None:
            try:
                job.terminate_and_wait()
            except (OSError, RuntimeError):
                cleanup_error = True
            finally:
                try:
                    job.close()
                except OSError:
                    cleanup_error = True
        if process is not None:
            try:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                if process.stdin is not None:
                    process.stdin.close()
            except (OSError,subprocess.SubprocessError):
                cleanup_error = True
        if cleanup_error:
            raise OfficeRuntimeSafetyError('旧DOC转换进程退出无法确认，已保留隔离目录并暂停后续转换，请重启服务')


@dataclass
class _OfficeLease:
    engine: Path
    safe: bool = True


@contextmanager
def office_workspace(*,prefix='qbank-office-'):
    """One native slot, sequential nested calls, distinct owned directories.

    A legacy conversion has completed its native job before yielding its DOCX.
    Its parser may render drawings on the same thread without reacquiring the
    slot. An unsafe inner exit poisons the entire lease, including outer work.
    """
    lease = getattr(_LOCAL,'lease',None)
    owns_slot = lease is None
    if owns_slot:
        engine = resolve_engine()
        if not _SLOT.acquire(timeout=2):
            raise BadRequestError('本机Office文档转换忙，请稍后重试')
        lease = _OfficeLease(engine)
        _LOCAL.lease = lease
    elif not lease.safe:
        raise OfficeRuntimeSafetyError('Office转换退出无法确认，已暂停后续转换，请重启服务')
    work = None
    try:
        work = Path(tempfile.mkdtemp(prefix=prefix)).resolve()
        profile = work/'profile/user'
        profile.mkdir(parents=True)
        (profile/'registrymodifications.xcu').write_text(_PROFILE,encoding='utf-8')
        (work/'output').mkdir()
        yield lease.engine,work
    except OfficeRuntimeSafetyError:
        lease.safe = False
        logger.warning('Office转换退出无法确认，保留租约目录并暂停后续转换')
        raise
    finally:
        try:
            if lease.safe and work is not None:
                try:
                    shutil.rmtree(work)
                except OSError:
                    lease.safe = False
                    logger.warning('Office临时目录清理失败，暂停后续转换')
                    raise OfficeRuntimeSafetyError('Office临时目录清理失败，已暂停后续转换，请重启服务') from None
        finally:
            if owns_slot:
                del _LOCAL.lease
                if lease.safe:
                    _SLOT.release()
                elif sys.exc_info()[0] is None:
                    raise OfficeRuntimeSafetyError('Office转换退出无法确认，已暂停后续转换，请重启服务')


@contextmanager
def converted_docx(source):
    with office_workspace() as (engine,work):
        maximum = settings.SMART_DOC_MAX_UPLOAD_MB * 1024**2
        with Path(source).open('rb') as stream:
            data = stream.read(maximum+1)
        if len(data) > maximum:
            raise PayloadTooLargeError('旧DOC文件超过上传预算，请拆分文档')
        validate_legacy_word(data)
        (work/'source.doc').write_bytes(data)
        try:
            run_office(engine,work,settings.OFFICE_CONVERT_TIMEOUT_SECONDS)
        except OfficeRuntimeSafetyError:
            logger.warning('旧DOC进程退出无法确认，保留隔离文件并暂停后续转换')
            raise
        except (OSError,subprocess.SubprocessError) as exc:
            raise BadRequestError('旧DOC转换失败或超时，请另存为.docx后重试') from exc
        output = work/'output/source.docx'
        if not output.is_file() or output.is_symlink():
            raise BadRequestError('旧DOC转换未产生有效输出，请另存为.docx后重试')
        if output.stat().st_size > maximum:
            raise PayloadTooLargeError('旧DOC转换输出超过上传预算，请拆分文档')
        validate_smart_doc_upload('source.docx',output.read_bytes())
        yield output
