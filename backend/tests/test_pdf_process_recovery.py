"""Actual parent death and conservative startup cleanup, with identity checks."""
import asyncio
import json
from pathlib import Path
import sys

import pytest

from app.services.pdf_process import service
from app.services.pdf_process.recovery import open_identity, recover_stale_directories, write_owner


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['before_guard', 'before_go', 'running'])
async def test_real_parent_death_stops_worker_then_startup_recovers_files(tmp_path, monkeypatch, stage):
    parent = await asyncio.create_subprocess_exec(
        sys._base_executable if sys.platform == 'win32' else sys.executable,
        '-m', 'tests.pdf_process_parent', str(tmp_path), stage,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    anchor = None
    try:
        async with asyncio.timeout(10):
            while not (tmp_path / 'observed.json').exists():
                assert parent.returncode is None
                await asyncio.sleep(.02)
        observed = json.loads((tmp_path / 'observed.json').read_text(encoding='utf-8'))
        directory = Path(observed['directory'])
        child = observed['child']
        anchor = open_identity(child['pid'], child['created_identity'])
        assert anchor is not None and anchor.alive()
        # Active same-generation owner and unknown directory must survive.
        active = tmp_path / 'qbank-pdf-active'
        active.mkdir()
        write_owner(active, 'a' * 32)
        unknown = tmp_path / 'qbank-pdf-unknown'
        unknown.mkdir()
        (unknown / 'keep').write_text('unknown', encoding='ascii')
        parent.kill()
        await parent.wait()
        async with asyncio.timeout(5):
            while anchor.alive():
                await asyncio.sleep(.02)
        assert directory.exists()
        monkeypatch.setattr(service, 'recover_stale_directories',
                            lambda: recover_stale_directories(tmp_path))
        await service.startup_pdf_workers()
        assert not directory.exists()
        assert active.exists() and (unknown / 'keep').exists()
    finally:
        if parent.returncode is None:
            parent.kill()
        await parent.wait()
        if anchor is not None:
            if anchor.alive():
                await asyncio.to_thread(anchor.terminate_and_wait, 3)
            anchor.close()


def test_recovery_retains_unconfirmed_spawn_and_invalid_markers(tmp_path, monkeypatch):
    from app.services.pdf_process import recovery
    for name, marker in [('unconfirmed', {'parent_pid': 1, 'parent_identity': 'gone',
            'token': 'a' * 32, 'spawning': True}), ('malformed', {'parent_pid': 'wrong'})]:
        directory = tmp_path / f'qbank-pdf-{name}'
        directory.mkdir()
        (directory / 'owner.json').write_text(json.dumps(marker), encoding='utf-8')
    monkeypatch.setattr(recovery, 'open_identity', lambda *args: None)
    assert recover_stale_directories(tmp_path) == 0
    assert len(list(tmp_path.glob('qbank-pdf-*'))) == 2
