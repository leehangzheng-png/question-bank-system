"""An atomic progress rename must not look like a broken private directory."""
from pathlib import Path
from tests.test_export_task_files import artifacts


def test_quota_scan_tolerates_atomic_temporary_disappearing(tmp_path, monkeypatch):
    import app.services.export_tasks.files as module
    files, claim = artifacts(tmp_path)
    directory = files.prepare(claim)
    temporary = directory / '..progress.json.temporary.part'
    temporary.write_bytes(b'progress')
    original = module.check_path
    def renamed_before_stat(path, **kwargs):
        if path == temporary:
            path.unlink(missing_ok=True)
        return original(path, **kwargs)
    monkeypatch.setattr(module, 'check_path', renamed_before_stat)
    assert files.usage_bytes() < 4096
    assert files.quota_available()
