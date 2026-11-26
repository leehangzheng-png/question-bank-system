"""Loopback fixture with private storage and one authenticated error probe."""
import argparse
import os
from pathlib import Path
import shutil


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--port', required=True, type=int)
    args = parser.parse_args()
    root = Path(args.root).resolve(strict=True)
    if not (root / '.api-trace-fixture').is_file():
        raise RuntimeError('owned fixture marker required')
    shutil.copytree(Path(__file__).resolve().parents[1] / 'alembic', root / 'alembic',
                    ignore=shutil.ignore_patterns('__pycache__'))
    for key, value in {
        'APP_ENV': 'test', 'DEBUG': 'false', 'DB_TYPE': 'sqlite', 'SQLITE_PATH': str(root / 'data/test.db'),
        'UPLOAD_DIR': str(root / 'uploads'), 'BACKUP_DIR': str(root / 'backups'),
        'EXPORT_TASK_DIR': str(root / 'exports'), 'LOG_DIR': str(root / 'logs'),
        'TEMPLATE_DIR': str(root / 'templates'), 'AI_API_KEY': '', 'APP_WORKER_COUNT': '1',
        'INITIAL_ADMIN_USERNAME': 'trace-test',
    }.items():
        os.environ[key] = value
    import uvicorn
    from fastapi import Depends
    from app.main import app
    from app.dependencies import get_admin_user

    @app.get('/api/__test__/trace-error')
    async def error(user=Depends(get_admin_user)):
        raise RuntimeError('isolated browser fixture failure')

    uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False)


if __name__ == '__main__':
    main()
