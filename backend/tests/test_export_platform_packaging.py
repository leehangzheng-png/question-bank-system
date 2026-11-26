"""Deployment gates for the same patched SQLite and real process tests."""
import json
from pathlib import Path
import subprocess
import sys

BACKEND = Path(__file__).resolve().parents[1]


def test_container_supplies_patched_sqlite_before_task_startup():
    docker = (BACKEND / 'Dockerfile').read_text(encoding='utf-8')
    assert 'tools/build_sqlite.py' in docker
    assert 'LD_LIBRARY_PATH=' in docker
    assert 'PYTHONPATH=/app' in docker
    assert 'sitecustomize.py' in docker


def test_ci_runs_process_contracts_on_windows_linux_and_real_browser():
    ci = (BACKEND.parent / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    assert 'windows-latest' in ci and 'ubuntu-latest' in ci
    assert 'tools/build_sqlite.py' in ci
    assert 'PYTHONPATH:' in ci
    assert 'tests/export-tasks-ui.mjs' in ci


def test_linux_source_archive_verification_accepts_pin_rejects_tampering(tmp_path):
    script = BACKEND / 'tools/build_sqlite.py'
    archive = BACKEND / 'vendor/sqlite/sqlite-amalgamation-3530400.zip'
    verified = subprocess.run([sys.executable, str(script), '--verify-only'], capture_output=True, text=True)
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)['version'] == '3.53.4'
    tampered = tmp_path / 'tampered.zip'
    tampered.write_bytes(archive.read_bytes() + b'changed')
    rejected = subprocess.run([sys.executable, str(script), '--verify-only', '--archive', str(tampered)], capture_output=True, text=True)
    assert rejected.returncode != 0
    assert 'checksum' in rejected.stderr
