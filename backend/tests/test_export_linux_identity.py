"""OS-only Linux seam; runnable without app dependencies in an isolated probe."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4
import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith('linux'), reason='real Linux boot/pidfd identity')


def module():
    source = Path(__file__).resolve().parents[1] / 'app/services/export_tasks/runtime_linux.py'
    spec = importlib.util.spec_from_file_location('export_linux_os_probe', source)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def test_linux_process_identity_contains_the_real_boot_generation():
    api = module()
    identity = api.process_identity(os.getpid())
    boot = str(UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip()))
    assert identity.startswith(boot + ':')
    assert identity.removeprefix(boot + ':').isdigit()


def test_same_live_pid_starttime_from_another_boot_never_matches(monkeypatch):
    api = module()
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
    old = current = None
    try:
        old = api.LinuxProcess.open(child.pid)
        assert old and old.alive()
        read = Path.read_text
        new_boot = str(uuid4())
        def reboot(path, *args, **kwargs):
            if str(path) == '/proc/sys/kernel/random/boot_id':
                return new_boot + '\n'
            return read(path, *args, **kwargs)
        monkeypatch.setattr(Path, 'read_text', reboot)
        current = api.LinuxProcess.open(child.pid)
        assert current and current.alive()
        assert current.identity != old.identity
        mismatch = api.LinuxProcess.open(child.pid, expected_identity=old.identity)
        if mismatch:
            mismatch.close()
        assert mismatch is None
        assert child.poll() is None
    finally:
        for process in (old, current):
            if process:
                process.close()
        child.terminate()
        child.wait(timeout=5)


def test_old_identity_without_boot_is_rejected_without_signalling_a_live_process():
    api = module()
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])
    opened = None
    try:
        with pytest.raises(RuntimeError, match='boot'):
            opened = api.LinuxProcess.open(child.pid, expected_identity='123')
        assert child.poll() is None
    finally:
        if opened:
            opened.close()
        child.terminate()
        child.wait(timeout=5)
