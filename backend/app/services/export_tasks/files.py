"""Private, bounded artifact storage with process-local download occupancy."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
from uuid import uuid4
from loguru import logger
from app.exceptions import AppError, ConflictError, PayloadTooLargeError, ValidationError
from app.services.export_tasks.contracts import ExportResult

HEX_ID = re.compile(r'^[a-f0-9]{32}$')
CONTENT_TYPES = {
    'qbank': 'application/zip',
    'json': 'application/json; charset=utf-8', 'csv': 'text/csv; charset=utf-8',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'pdf': 'application/pdf',
    'pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
}


class ExportArtifactExpired(AppError):
    status_code = 410


def check_path(path: Path, *, must_exist=True):
    """Check lexical ancestors before resolve; Windows junctions are not symlinks."""
    for entry in reversed((path, *path.parents)):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            if must_exist and entry == path:
                raise ValidationError('导出资产不存在')
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValidationError('导出目录不能包含符号链接或重解析点')
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValidationError('导出资产必须是普通文件或目录')
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise ValidationError('导出资产不能使用硬链接')
    return path


def file_digest(path: Path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def check_complete(path, format):
    """Cheap truncation checks; never load a container directory or full JSON in the parent."""
    with path.open('rb') as stream:
        header = stream.read(128).lstrip(b'\xef\xbb\xbf \t\r\n')
        stream.seek(max(0, path.stat().st_size - 66000))
        tail = stream.read(66000).rstrip()
    if format == 'json':
        valid = ((header.startswith(b'[') and tail.endswith(b']'))
                 or (header.startswith(b'{') and tail.endswith(b'}')))
    elif format == 'pdf':
        valid = header.startswith(b'%PDF-') and tail.endswith(b'%%EOF')
    elif format in ('xlsx', 'docx', 'pptx', 'qbank'):
        valid = header.startswith(b'PK\x03\x04') and b'PK\x05\x06' in tail
    else:
        valid = bool(header) and b'\x00' not in header
    if not valid:
        raise ValidationError('导出结果为空或不完整')


class ArtifactReadLease:
    def __init__(self, path: Path, release):
        self.path = path
        self._release = release
        self._lock = threading.Lock()

    def release(self):
        with self._lock:
            if self._release is not None:
                release, self._release = self._release, None
                release()


class ExportTaskFiles:
    MAX_ENTRIES = 20000
    MAX_DEPTH = 10

    def __init__(self, root: Path, limits):
        self.root = Path(os.path.abspath(root))
        self.limits = limits
        self._generation = None
        self._lock = threading.RLock()
        self._readers = {}

    @property
    def generation(self):
        if self._generation is None:
            raise RuntimeError('导出目录未初始化')
        return self._generation

    def _write_atomic(self, target, data):
        temporary = target.with_name(f'.{target.name}.{uuid4().hex}.part')
        check_path(target.parent)
        try:
            with temporary.open('xb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            check_path(target, must_exist=False)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    def initialize(self):
        with self._lock:
            if self.root == Path(self.root.anchor):
                raise ValidationError('导出目录不能是磁盘根目录')
            check_path(self.root, must_exist=False)
            self.root.mkdir(parents=True, exist_ok=True)
            check_path(self.root)
            marker = self.root / '.generation'
            if not marker.exists():
                if any(self.root.iterdir()):
                    raise ValidationError('已有导出目录缺少代际标识，拒绝接管')
                with marker.open('xb') as stream:
                    stream.write((uuid4().hex + '\n').encode('ascii'))
                    stream.flush()
                    os.fsync(stream.fileno())
            check_path(marker)
            if marker.stat().st_size > 64:
                raise ValidationError('导出代际标识无效')
            generation = marker.read_text(encoding='ascii').strip()
            if not HEX_ID.fullmatch(generation):
                raise ValidationError('导出代际标识无效')
            self._generation = generation
            return generation

    def rotate_generation(self):
        with self._lock:
            generation = uuid4().hex
            self._write_atomic(self.root / '.generation', (generation + '\n').encode('ascii'))
            self._generation = generation
            return generation

    def _task_dir(self, task_id):
        if not HEX_ID.fullmatch(task_id):
            raise ValidationError('导出任务标识无效')
        folder = self.root / task_id
        check_path(folder, must_exist=False)
        return folder

    def _owner(self, folder):
        marker = check_path(folder / '.owner.json')
        if marker.stat().st_size > 1024:
            raise ValidationError('导出任务归属标识无效')
        try:
            owner = json.loads(marker.read_text(encoding='utf-8'))
        except (ValueError, UnicodeError) as error:
            raise ValidationError('导出任务归属标识无效') from error
        if (not isinstance(owner, dict) or set(owner) != {'version', 'task_id', 'claim_token', 'generation'}
            or owner['version'] != 1 or owner['task_id'] != folder.name
            or any(not isinstance(owner[key], str) or not HEX_ID.fullmatch(owner[key])
                   for key in ('task_id', 'claim_token', 'generation'))):
            raise ValidationError('导出任务归属标识无效')
        return owner

    def _scan(self, folder):
        """No following links; a bounded walk also covers third-party temporary files."""
        entries = []
        stack = [(check_path(folder), 0)]
        while stack:
            current, depth = stack.pop()
            if depth > self.MAX_DEPTH:
                raise ValidationError('导出目录层级超出预算')
            with os.scandir(current) as children:
                for child in children:
                    path = check_path(Path(child.path), must_exist=False)
                    try:
                        info = path.lstat()
                    except FileNotFoundError:
                        # A worker atomically replaced a progress/spec temporary.
                        continue
                    entries.append(path)
                    if len(entries) > self.MAX_ENTRIES:
                        raise PayloadTooLargeError('导出目录文件数量超出预算')
                    if stat.S_ISDIR(info.st_mode):
                        stack.append((path, depth + 1))
        return entries

    def usage_bytes(self):
        total = 0
        for path in self._scan(self.root):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
        return total

    def quota_available(self):
        with self._lock:
            try:
                reserved = self.limits.input_bytes + self.limits.images_bytes + self.limits.output_bytes
                return self.usage_bytes() + reserved <= self.limits.disk_bytes
            except (OSError, AppError) as error:
                logger.warning('导出目录配额检查失败: {}', type(error).__name__)
                return False

    def prepare(self, claim):
        with self._lock:
            if claim.runtime_generation != self.generation:
                raise ExportArtifactExpired('导出数据已变更，请重新创建')
            if not self.quota_available():
                raise PayloadTooLargeError('导出目录空间不足')
            folder = self._task_dir(claim.task_id)
            folder.mkdir(exist_ok=False)
            owner = dict(version=1, task_id=claim.task_id, claim_token=claim.claim_token,
                         generation=claim.runtime_generation)
            try:
                with (folder / '.owner.json').open('xb') as stream:
                    stream.write(json.dumps(owner, separators=(',', ':')).encode('utf-8'))
                return folder
            except BaseException:
                (folder / '.owner.json').unlink(missing_ok=True)
                folder.rmdir()
                raise

    def publish(self, claim, partial_name):
        with self._lock:
            folder = self._task_dir(claim.task_id)
            owner = self._owner(folder)
            if owner['generation'] != self.generation or owner['claim_token'] != claim.claim_token:
                raise ExportArtifactExpired('导出任务已失效')
            if partial_name != f'result.{claim.format}.part':
                raise ValidationError('导出临时文件标识无效')
            partial = check_path(folder / partial_name)
            size = partial.stat().st_size
            if not partial.is_file() or size == 0:
                raise ValidationError('导出结果为空或不完整')
            if size > self.limits.output_bytes or self.usage_bytes() > self.limits.disk_bytes:
                raise PayloadTooLargeError('导出结果超出文件预算')
            check_complete(partial, claim.format)
            final = folder / f'result.{claim.format}'
            if final.exists():
                raise ConflictError('导出结果已发布')
            digest = file_digest(partial)
            os.replace(partial, final)
            return ExportResult(relative_name=f'{claim.task_id}/{final.name}', size_bytes=size,
                                sha256=digest, content_type=CONTENT_TYPES[claim.format],
                                filename=f'question_export_{claim.task_id[:8]}.{claim.format}')

    def acquire_read(self, task):
        with self._lock:
            if task.status == 'expired':
                raise ExportArtifactExpired('导出文件已过期，请重新创建')
            if task.status != 'succeeded':
                raise ConflictError('导出结果尚不可下载')
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if task.runtime_generation != self.generation or task.expires_at <= now:
                raise ExportArtifactExpired('导出文件已过期，请重新创建')
            try:
                folder = self._task_dir(task.id)
                owner = self._owner(folder)
                if owner['generation'] != task.runtime_generation:
                    raise ValidationError('导出任务代际无效')
                expected = f'{task.id}/result.{task.format}'
                if task.result_relative_name != expected:
                    raise ValidationError('导出结果标识无效')
                path = check_path(self.root / expected)
                if (not path.is_file() or path.stat().st_size != task.result_size_bytes
                    or not 0 < task.result_size_bytes <= self.limits.output_bytes
                    or file_digest(path) != task.result_sha256):
                    raise ValidationError('导出结果完整性校验失败')
            except (OSError, AppError) as error:
                raise ExportArtifactExpired('导出文件已过期，请重新创建') from error
            self._readers[task.id] = self._readers.get(task.id, 0) + 1
            def release():
                with self._lock:
                    count = self._readers[task.id] - 1
                    if count:
                        self._readers[task.id] = count
                    else:
                        del self._readers[task.id]
            return ArtifactReadLease(path, release)

    def cleanup(self, task_id):
        with self._lock:
            if not HEX_ID.fullmatch(task_id):
                raise ValidationError('导出任务标识无效')
            if self._readers.get(task_id):
                return False
            owner = None
            try:
                folder = self._task_dir(task_id)
                if not folder.exists():
                    return True
                owner = self._owner(folder)
                entries = self._scan(folder)
                # Validate the entire tree before deleting any owned entry.
                for path in sorted(entries, key=lambda item: len(item.parts), reverse=True):
                    if path == folder / '.owner.json':
                        continue
                    path.rmdir() if path.is_dir() else path.unlink()
                (folder / '.owner.json').unlink()
                folder.rmdir()
                return True
            except (OSError, AppError) as error:
                if owner is not None:
                    try:
                        check_path(folder)
                        marker = folder / '.owner.json'
                        if not marker.exists():
                            self._write_atomic(marker, json.dumps(owner).encode('utf-8'))
                    except (OSError, AppError) as marker_error:
                        logger.warning('导出清理归属标识保留失败: {}', type(marker_error).__name__)
                logger.warning('导出任务文件清理失败，将稍后重试: {}', type(error).__name__)
                return False
