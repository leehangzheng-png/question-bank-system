"""Isolated pytest entry: python -S tools/run_tests.py [pytest arguments]."""
from __future__ import annotations

import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True

BACKEND = Path(__file__).resolve().parents[1]


def main() -> int:
    # Coverage's .pth hook may import SQLite before sitecustomize. Require an
    # explicit early entry, then initialize this interpreter's normal site.
    if not sys.flags.no_site:
        raise SystemExit('Use: python -S tools/run_tests.py [pytest arguments]')
    sys.path.insert(0, str(BACKEND))
    from sqlite_runtime import load_sqlite_library
    load_sqlite_library()
    import site
    site.main()
    import sqlite3
    if sqlite3.sqlite_version != '3.53.4':
        raise RuntimeError('Build/load project SQLite 3.53.4 before running tests')

    import tempfile
    from unittest.mock import patch
    from pydantic_settings.sources import DotEnvSettingsSource
    import pytest

    os.chdir(BACKEND)
    with tempfile.TemporaryDirectory(prefix='qbank-tests-', ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        os.environ.update(APP_ENV='test', DB_TYPE='sqlite', APP_WORKER_COUNT='1',
                          AI_API_KEY='', VISION_AI_API_KEY='', VISION_AI_API_BASE='', VISION_AI_MODEL='',
                          EMBEDDING_API_KEY='', EMBEDDING_API_BASE='', EMBEDDING_MODEL='',
                          PYTHONDONTWRITEBYTECODE='1')
        for key in ('SECRET_KEY', 'INITIAL_ADMIN_PASSWORD'):
            os.environ.pop(key, None)
        for key, relative in {'SQLITE_PATH': 'data/test.db', 'UPLOAD_DIR': 'uploads',
                              'BACKUP_DIR': 'backups', 'EXPORT_TASK_DIR': 'exports',
                              'LOG_DIR': 'logs', 'TEMPLATE_DIR': 'templates'}.items():
            os.environ[key] = str(root / relative)
        # Only the initial app configuration is isolated; tests explicitly testing
        # dotenv/production settings can still construct their own Settings objects.
        with patch.object(DotEnvSettingsSource, '_read_env_files', return_value={}):
            import app.config

        class TestPolicy:
            def pytest_configure(self, config):
                from app.limiter import limiter
                limiter.enabled = False

        print(f'Isolated tests: SQLite {sqlite3.sqlite_version}; {root}', flush=True)
        try:
            return pytest.main(['-c', str(BACKEND / 'pytest.ini'), '--rootdir', str(BACKEND),
                                *(sys.argv[1:] or ['tests/'])], plugins=[TestPolicy()])
        finally:
            from loguru import logger
            logger.remove()


if __name__ == '__main__':
    raise SystemExit(main())
