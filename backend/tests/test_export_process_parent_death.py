"""Kill only the temporary probe parent; guarded child must exit without a scheduler."""
import asyncio
import os
from pathlib import Path
import sys
import pytest
from app.services.export_tasks.contracts import WorkerIdentity
from tests.test_export_process_runtime import worker_spec, probe_runtime, wait_for_file


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['before_guard', 'before_go', 'after_go'])
async def test_parent_crash_kills_guarded_child(tmp_path, stage):
    spec = worker_spec(tmp_path)
    source = tmp_path / 'parent-spec.json'
    source.write_text(spec.model_dump_json(), encoding='utf-8')
    executable = sys._base_executable if sys.platform == 'win32' else sys.executable
    environment = dict(os.environ)
    if sys.platform == 'win32':
        environment['PYTHONPATH'] = str(Path(sys.prefix) / 'Lib' / 'site-packages')
    parent = await asyncio.create_subprocess_exec(executable, '-m', 'tests.export_worker_probe', str(source), stage,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, env=environment)
    recovery = probe_runtime(spec)
    identity = None
    try:
        observed = spec.work_dir / 'observed.json'
        await wait_for_file(observed)
        identity = WorkerIdentity.model_validate_json(observed.read_bytes())
        if stage == 'after_go':
            await wait_for_file(spec.work_dir / 'heartbeat')
        else:
            assert not (spec.work_dir / 'heartbeat').exists()
        assert recovery.is_identity_alive(identity)
        if stage == 'before_guard':
            assert not (spec.work_dir.parent / '.worker.json').exists()
        parent.kill()
        await parent.wait()
        async with asyncio.timeout(8):
            while recovery.is_identity_alive(identity):
                await asyncio.sleep(0.05)
        assert not recovery.is_identity_alive(identity)
        recovery.acquire_instance_lock()
        await recovery.recover_previous()
        assert not (spec.work_dir.parent / '.worker.json').exists()
        if stage == 'before_go':
            assert not (spec.work_dir / 'heartbeat').exists()
    finally:
        if parent.returncode is None:
            parent.kill()
            await parent.wait()
        if recovery._instance is None:
            recovery.acquire_instance_lock()
        await recovery.recover_previous()
        recovery.close()
