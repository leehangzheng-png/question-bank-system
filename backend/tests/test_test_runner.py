"""Run the public test entry from another cwd with hostile inherited paths."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import pytest

BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('failing', [False, True])
def test_runner_uses_isolated_paths_and_propagates_failure(tmp_path, failing):
    runner = BACKEND / 'tools/run_tests.py'
    assert runner.is_file(), 'Full test setup must live in the project, not work logs'
    sentinel = tmp_path / 'do-not-touch.db'
    sentinel.write_bytes(b'unchanged')
    probe_source = '''
import os
from pathlib import Path
def test_isolation():
    import sqlite3
    from app.config import settings
    from app.limiter import limiter
    assert settings.APP_ENV == 'test'
    assert settings.SQLITE_PATH != os.environ['PROBE_SENTINEL']
    assert 'qbank-tests-' in str(settings.SQLITE_PATH)
    assert settings.AI_API_KEY == ''
    assert not limiter.enabled
    assert sqlite3.sqlite_version == '3.53.4'
def test_failure_is_not_swallowed():
    assert False, 'intentional runner exit probe'
'''
    env = {k: v for k, v in os.environ.items() if not k.startswith('COV_CORE_')}
    env.update(SQLITE_PATH=str(sentinel), PROBE_SENTINEL=str(sentinel), APP_ENV='production', PYTHONUTF8='1',
               AI_API_KEY='must-not-be-used', PYTHONDONTWRITEBYTECODE='1')
    # Keep collection within the project; cwd and inherited data remain external.
    # pytest 8.3 cross-drive collection can traverse Windows junction ancestors.
    with tempfile.TemporaryDirectory(prefix='runner-probe-', dir=BACKEND / 'tests') as directory:
        probe = Path(directory) / 'test_probe.py'
        probe.write_text(probe_source if failing else probe_source.split('def test_failure_')[0], encoding='utf-8')
        result = subprocess.run([sys.executable, '-S', str(runner), str(probe), '--no-cov', '-q'],
                                cwd=tmp_path, env=env, capture_output=True, text=True,
                                encoding='utf-8', timeout=45)
    assert result.returncode == (1 if failing else 0), result.stdout + result.stderr
    assert ('1 failed, 1 passed' if failing else '1 passed') in result.stdout, result.stdout + result.stderr
    assert sentinel.read_bytes() == b'unchanged'
