"""Trusted source metadata and atomic import accounting, shared by all entries."""
import hashlib
import json
from pathlib import Path

from app.exceptions import BadRequestError
from app.models.import_record import ImportRecord


def source_filename(value: str) -> str:
    name = Path(value.replace('\\', '/')).name
    if not name.strip() or len(name) > 255 or any(ord(char) < 32 for char in name):
        raise BadRequestError('原文件名无效或过长')
    return name


def snapshot_digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()


def audit_fields(*, owner_id, source_digest, source_kind, backup=None, duplicates=0, errors=None):
    return dict(owner_id=owner_id, source_digest=source_digest, source_kind=source_kind,
                backup_id=getattr(backup, 'id', None), duplicates_skipped=duplicates, errors=errors or [])


def record_result(record: ImportRecord) -> dict:
    return dict(import_id=record.id, filename=record.filename, format=record.format,
                total=record.total_count, success=record.success_count, fail=record.fail_count,
                duplicates_skipped=record.duplicates_skipped, errors=record.errors,
                backup_id=record.backup_id)
