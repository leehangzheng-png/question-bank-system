"""The project runtime must be patched before concurrent WAL readers/writers."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


def application_environment():
    # pytest-cov's .pth hook imports coverage/sqlite before sitecustomize. These
    # probes test production startup, without injecting a parent's coverage hook.
    return {key: value for key, value in os.environ.items() if not key.startswith('COV_CORE_')}


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows bundled SQLite loader')
def test_project_python_loads_patched_sqlite_before_importing_app():
    backend = Path(__file__).resolve().parents[1]
    environment = {**application_environment(), 'PYTHONDONTWRITEBYTECODE': '1',
                   'PYTHONPATH': str(backend) + os.pathsep + os.environ.get('PYTHONPATH', '')}
    result = subprocess.run([sys.executable, '-c', 'import sqlite3; print(sqlite3.sqlite_version)'],
                            cwd=backend, env=environment,
                            capture_output=True, text=True, timeout=10, check=True)
    assert result.stdout.strip() == '3.53.4'


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows bundled SQLite loader')
def test_application_import_binds_project_sqlite_without_pythonpath():
    environment = {**application_environment(), 'PYTHONDONTWRITEBYTECODE': '1'}
    environment.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, '-c', 'import app; import sqlite3; print(sqlite3.sqlite_version)'],
                            cwd=Path(__file__).resolve().parents[1], env=environment,
                            capture_output=True, text=True, timeout=10, check=True)
    assert result.stdout.strip() == '3.53.4'


@pytest.mark.asyncio
async def test_prepare_wal_rejects_affected_sqlite_version(export_db, monkeypatch):
    import sqlite3
    from app.services.export_tasks.reader import prepare_export_database
    monkeypatch.setattr(sqlite3, 'sqlite_version_info', (3, 49, 1))
    with pytest.raises(RuntimeError, match='SQLite'):
        await prepare_export_database(export_db.factory)


from tests.export_task_support import export_db
