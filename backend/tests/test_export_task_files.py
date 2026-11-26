"""Private artifacts, generations and download occupancy use real temporary files."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import os
import pytest
from app.config import settings
from app.exceptions import AppError
from app.services.export_tasks.contracts import ExportTaskClaim, ExportTaskLimits


def artifacts(tmp_path):
    from app.services.export_tasks.files import ExportTaskFiles
    limits = ExportTaskLimits.from_settings(settings).model_copy(update={
        'input_bytes': 16, 'images_bytes': 16, 'output_bytes': 128, 'disk_bytes': 4096})
    files = ExportTaskFiles(tmp_path / 'private', limits)
    generation = files.initialize()
    claim = ExportTaskClaim(task_id=uuid4().hex, claim_token=uuid4().hex,
        user_id=1, username='test', question_ids=(1,), format='json', watermark=True,
        runtime_generation=generation, started_at=datetime.now(timezone.utc).replace(tzinfo=None))
    return files, claim


def completed_task(claim, result):
    return SimpleNamespace(id=claim.task_id, status='succeeded', format=claim.format,
        runtime_generation=claim.runtime_generation, result_relative_name=result.relative_name,
        result_size_bytes=result.size_bytes, result_sha256=result.sha256,
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1))


def publish(files, claim):
    folder = files.prepare(claim)
    (folder / 'result.json.part').write_bytes(b'[{"id":1}]')
    return files.publish(claim, 'result.json.part')


def test_partial_result_is_not_public(tmp_path):
    files, claim = artifacts(tmp_path)
    folder = files.prepare(claim)
    (folder / 'result.json.part').write_bytes(b'[{"id":1}]')
    unpublished = SimpleNamespace(id=claim.task_id, status='running', runtime_generation=files.generation)
    with pytest.raises(AppError) as error:
        files.acquire_read(unpublished)
    assert error.value.status_code == 409
    assert not (folder / 'result.json').exists()


def test_expiry_does_not_remove_active_download(tmp_path):
    files, claim = artifacts(tmp_path)
    result = publish(files, claim)
    task = completed_task(claim, result)
    lease = files.acquire_read(task)
    task.expires_at -= timedelta(days=2)
    assert files.cleanup(task.id) is False
    assert lease.path.read_bytes() == b'[{"id":1}]'
    lease.release()
    lease.release()
    assert files.cleanup(task.id) is True
    assert files.cleanup(task.id) is True


def test_reparse_or_foreign_directory_is_not_cleaned(tmp_path):
    files, claim = artifacts(tmp_path)
    foreign = files.root / uuid4().hex
    foreign.mkdir()
    sentinel = foreign / 'sentinel'
    sentinel.write_bytes(b'keep')
    assert files.cleanup(foreign.name) is False
    assert sentinel.read_bytes() == b'keep'


def test_generation_is_persistent_and_revokes_old_result(tmp_path):
    from app.services.export_tasks.files import ExportTaskFiles
    files, claim = artifacts(tmp_path)
    result = publish(files, claim)
    assert ExportTaskFiles(files.root, files.limits).initialize() == files.generation
    previous = files.generation
    assert files.rotate_generation() != previous
    with pytest.raises(AppError) as error:
        files.acquire_read(completed_task(claim, result))
    assert error.value.status_code == 410


@pytest.mark.parametrize('content', [b'', b'x' * 129])
def test_zero_or_oversized_output_is_not_published(tmp_path, content):
    files, claim = artifacts(tmp_path)
    folder = files.prepare(claim)
    (folder / 'result.json.part').write_bytes(content)
    with pytest.raises(AppError):
        files.publish(claim, 'result.json.part')
    assert not (folder / 'result.json').exists()


def test_digest_mismatch_refuses_download(tmp_path):
    files, claim = artifacts(tmp_path)
    result = publish(files, claim)
    task = completed_task(claim, result)
    (files.root / result.relative_name).write_bytes(b'[{"id":2}]')
    with pytest.raises(AppError) as error:
        files.acquire_read(task)
    assert error.value.status_code == 410


def test_invalid_relative_names_are_rejected(tmp_path):
    files, claim = artifacts(tmp_path)
    files.prepare(claim)
    for name in ('../result.json.part', 'other.part', '/result.json.part'):
        with pytest.raises(AppError):
            files.publish(claim, name)
    for task_id in ('..', 'invalid', 'a' * 31):
        with pytest.raises(AppError):
            files.cleanup(task_id)


def test_quota_rejects_new_work_without_deleting_results(tmp_path):
    files, claim = artifacts(tmp_path)
    result = publish(files, claim)
    files.limits = files.limits.model_copy(update={'disk_bytes': 1})
    assert files.quota_available() is False
    assert (files.root / result.relative_name).exists()


def test_cleanup_write_failure_keeps_ownership_for_retry(tmp_path, monkeypatch):
    files, claim = artifacts(tmp_path)
    result = publish(files, claim)
    real_unlink = Path.unlink
    def refuse_result(path, *args, **kwargs):
        if path.name == 'result.json':
            raise PermissionError('synthetic locked result')
        return real_unlink(path, *args, **kwargs)
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, 'unlink', refuse_result)
        assert files.cleanup(claim.task_id) is False
        assert (files.root / claim.task_id / '.owner.json').exists()
    assert files.cleanup(claim.task_id) is True


def test_truncated_result_is_not_published(tmp_path):
    files, claim = artifacts(tmp_path)
    folder = files.prepare(claim)
    (folder / 'result.json.part').write_bytes(b'[{"id":')
    with pytest.raises(AppError):
        files.publish(claim, 'result.json.part')
    assert not (folder / 'result.json').exists()


@pytest.mark.skipif(os.name != 'nt', reason='Windows junction verification')
def test_real_windows_junction_is_rejected_before_cleanup(tmp_path):
    import _winapi
    if not hasattr(_winapi, 'CreateJunction'):
        pytest.skip('Junction creation API unavailable')
    files, claim = artifacts(tmp_path)
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    sentinel = foreign / 'keep'
    sentinel.write_bytes(b'keep')
    junction = files.root / uuid4().hex
    _winapi.CreateJunction(str(foreign), str(junction))
    try:
        assert junction.lstat().st_file_attributes & 0x400
        assert files.cleanup(junction.name) is False
        assert sentinel.read_bytes() == b'keep'
        from app.services.export_tasks.files import ExportTaskFiles
        with pytest.raises(AppError):
            ExportTaskFiles(junction / 'private', files.limits).initialize()
    finally:
        junction.rmdir()


def test_hardlink_is_rejected_before_any_owned_file_is_deleted(tmp_path):
    files, claim = artifacts(tmp_path)
    folder = files.prepare(claim)
    foreign = tmp_path / 'keep'
    foreign.write_bytes(b'keep')
    os.link(foreign, folder / 'linked')
    assert files.cleanup(claim.task_id) is False
    assert foreign.read_bytes() == b'keep'
    assert (folder / '.owner.json').exists()
