"""内嵌矢量预览的容器预检和有资源限制的 Windows 渲染。"""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time

from PIL import Image

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.image_container_budget import ImageDecodeBudget
from app.services.image_validation import validate_image

MAX_METAFILE_BYTES = 8 * 1024**2
MAX_METAFILE_RECORDS = 10_000
METAFILE_DPI = 144
MAX_NATIVE_DIMENSION = 65535  # Pillow's native DIB header stores each side in a WORD.
WORKER_TIMEOUT = 10.0
DOCUMENT_TIMEOUT = 30.0
WORKER_MEMORY_BYTES = 512 * 1024**2
_WORKER = Path(__file__).with_name('word_metafile_worker.py')
_SLOT = threading.BoundedSemaphore(1)


@dataclass(frozen=True)
class MetafileInfo:
    kind: str
    width: int
    height: int


def _require(condition):
    if not condition:
        raise BadRequestError('WMF/EMF预览格式不支持或损坏；请转为PNG图片后导入')


def is_standard_wmf(data):
    return data[:4] in (b'\x01\x00\x09\x00', b'\x02\x00\x09\x00')


def _wmf_records(data, base):
    _require(len(data) >= base + 24)
    kind, header_words, version, words, objects, max_record, unused = struct.unpack_from('<HHHIHIH', data, base)
    _require(kind in (1, 2) and header_words == 9 and version in (0x100, 0x300)
             and words * 2 == len(data) - base and objects <= 4096 and unused == 0)
    offset, records = base + 18, 0
    while offset < len(data):
        _require(offset + 6 <= len(data))
        size, record_kind = struct.unpack_from('<IH', data, offset)
        _require(3 <= size <= max_record and offset + size * 2 <= len(data))
        records += 1
        if records > MAX_METAFILE_RECORDS:
            raise PayloadTooLargeError('WMF/EMF预览记录数量超过上限')
        offset += size * 2
        if record_kind == 0:
            _require(size == 3 and offset == len(data))
            return
    _require(False)


def _info(kind, width, height):
    if not (0 < width <= MAX_NATIVE_DIMENSION and 0 < height <= MAX_NATIVE_DIMENSION):
        raise PayloadTooLargeError('WMF/EMF预览单边像素超过原生渲染上限')
    return MetafileInfo(kind, width, height)


def preflight_metafile(data, *, size_hint=None):
    """只读取有界容器头和记录范围，不创建原生渲染器。尺寸为输出的向上取整上界。"""
    if len(data) > min(MAX_METAFILE_BYTES, settings.MAX_UPLOAD_SIZE_MB * 1024**2):
        raise PayloadTooLargeError('WMF/EMF预览字节超过上限，请转为PNG图片后导入')
    _require(len(data) >= 18)
    if is_standard_wmf(data):
        _wmf_records(data, 0)
        if (not isinstance(size_hint, tuple) or len(size_hint) != 2
                or any(type(value) is not int or value <= 0 for value in size_hint)):
            raise BadRequestError('标准WMF缺少有效的Word显示尺寸；请保留图片的明确宽高后导入')
        return _info('wmf', *size_hint)
    if data.startswith(b'\xd7\xcd\xc6\x9a'):
        _require(len(data) >= 40)
        _, handle, x0, y0, x1, y1, inch, reserved, checksum = struct.unpack_from('<IHhhhhHIH', data)
        _require(handle == reserved == 0 and x1 > x0 and y1 > y0 and inch > 0)
        check = 0
        for value in struct.unpack_from('<10H', data):
            check ^= value
        _require(check == checksum)
        _wmf_records(data, 22)
        width = ((x1 - x0) * METAFILE_DPI + inch - 1) // inch
        height = ((y1 - y0) * METAFILE_DPI + inch - 1) // inch
        return _info('wmf', width, height)

    _require(len(data) >= 88 and data[:4] == b'\x01\x00\x00\x00' and data[40:44] == b' EMF')
    header_size = struct.unpack_from('<I', data, 4)[0]
    x0, y0, x1, y1, fx0, fy0, fx1, fy1 = struct.unpack_from('<8i', data, 8)
    version, size, count = struct.unpack_from('<III', data, 44)
    _require(88 <= header_size <= len(data) and header_size % 4 == 0 and version == 0x10000
             and size == len(data) and x1 > x0 and y1 > y0 and fx1 > fx0 and fy1 > fy0)
    # Pillow 在 open 阶段会读取原始像素边界；也必须先门禁，不能只检查最终缩放尺寸。
    ImageDecodeBudget().admit(x1 - x0, y1 - y0)
    if count > MAX_METAFILE_RECORDS:
        raise PayloadTooLargeError('WMF/EMF预览记录数量超过上限')
    offset, records = header_size, 1
    while offset < len(data):
        _require(offset + 8 <= len(data))
        record_kind, record_size = struct.unpack_from('<II', data, offset)
        _require(record_size >= 8 and record_size % 4 == 0 and offset + record_size <= len(data))
        records += 1
        _require(records <= count)
        offset += record_size
        if record_kind == 14:
            _require(record_size >= 20 and offset == len(data) and records == count)
            break
    else:
        _require(False)
    return _info('emf', ((fx1 - fx0) * METAFILE_DPI + 2539) // 2540,
                 ((fy1 - fy0) * METAFILE_DPI + 2539) // 2540)


def _run_worker(data, info, timeout):
    from app.services.export_tasks.runtime_windows import WindowsJob, WindowsProcess

    job = None
    process = None
    try:
        job = WindowsJob(WORKER_MEMORY_BYTES)
        with tempfile.TemporaryDirectory(prefix='word-vector-') as directory:
            source, output = Path(directory) / ('preview.' + info.kind), Path(directory) / 'preview.png'
            source.write_bytes(data)
            try:
                # Match export/PDF workers: a Windows venv redirector adds a PID
                # and can corrupt Unicode script paths. Bind the native process
                # to the Job, with this environment's dependencies explicitly.
                environment = {key: value for key, value in os.environ.items()
                               if not key.startswith('COV_CORE_')}
                environment['PYTHONPATH'] = os.pathsep.join(filter(None, [
                    str(Path(sys.prefix) / 'Lib/site-packages'), environment.get('PYTHONPATH')]))
                environment.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
                process = subprocess.Popen(
                    [sys._base_executable, str(_WORKER), str(source), str(output), str(METAFILE_DPI),
                     str(info.width), str(info.height)], stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW, env=environment)
                handle = WindowsProcess.open(process.pid)
                _require(handle is not None)
                try:
                    job.attach(handle)
                finally:
                    handle.close()
                # 子进程直到 Job 挂接完成才导入 Pillow 并解码。
                process.stdin.write(b'G')
                process.stdin.close()
                try:
                    code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired as exc:
                    raise BadRequestError('WMF/EMF预览渲染超时；请转为PNG图片后导入') from exc
                if code != 0 or not output.is_file():
                    raise BadRequestError('WMF/EMF预览渲染失败；请转为PNG图片后导入')
                if output.stat().st_size > min(MAX_METAFILE_BYTES, settings.MAX_UPLOAD_SIZE_MB * 1024**2):
                    raise PayloadTooLargeError('WMF/EMF渲染图片字节超过上限')
                png = output.read_bytes()
                validate_image(png)
                with Image.open(BytesIO(png), formats=['PNG']) as image:
                    _require(0 < image.width <= info.width and 0 < image.height <= info.height)
                return png
            finally:
                # 先关 Job 杀死其所有进程，再确认退出，最后清理临时文件。
                job.close()
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=5)
                    if process.stdin is not None:
                        process.stdin.close()
    except (OSError, subprocess.SubprocessError) as exc:
        raise BadRequestError('本地WMF/EMF预览转换不可用；请转为PNG图片后导入') from exc
    finally:
        if job is not None:
            job.close()


class MetafileRenderer:
    """每份文档共用输出像素预算与总渲染时间；单进程渲染并复用已有 Windows Job 保护。"""
    def __init__(self):
        self.budget = ImageDecodeBudget()
        self.deadline = None

    def render(self, data, *, size_hint=None):
        info = preflight_metafile(data, size_hint=size_hint)
        self.budget.admit(info.width, info.height)
        if sys.platform != 'win32' or not hasattr(Image.core, 'drawwmf'):
            raise BadRequestError('当前平台没有WMF/EMF渲染器；请转为PNG图片后导入')
        if self.deadline is None:
            self.deadline = time.monotonic() + DOCUMENT_TIMEOUT
        if not _SLOT.acquire(timeout=min(2, max(0, self.deadline - time.monotonic()))):
            raise BadRequestError('本地WMF/EMF转换忙，请稍后重试')
        try:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise BadRequestError('文档WMF/EMF转换总时间超过上限，请拆分导入')
            return _run_worker(data, info, min(WORKER_TIMEOUT, remaining))
        finally:
            _SLOT.release()
