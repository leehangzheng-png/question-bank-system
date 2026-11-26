"""Owned loopback fixture for real package download/upload, never production paths."""
import argparse
from contextlib import asynccontextmanager
import os
from pathlib import Path
import shutil


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--source', action='store_true')
    args = parser.parse_args()
    root = Path(args.root).resolve(strict=True)
    if not (root / '.exchange-ui-fixture').is_file():
        raise RuntimeError('owned fixture marker required')
    shutil.copytree(Path(__file__).resolve().parents[1] / 'alembic', root / 'alembic',
                    ignore=shutil.ignore_patterns('__pycache__'))
    for key, value in {
        'APP_ENV': 'test', 'DB_TYPE': 'sqlite', 'SQLITE_PATH': str(root / 'data/test.db'),
        'UPLOAD_DIR': str(root / 'uploads'), 'BACKUP_DIR': str(root / 'backups'),
        'EXPORT_TASK_DIR': str(root / 'exports'), 'LOG_DIR': str(root / 'logs'),
        'TEMPLATE_DIR': str(root / 'templates'), 'AI_API_KEY': '', 'APP_WORKER_COUNT': '1',
        'INITIAL_ADMIN_USERNAME': 'exchange-test',
    }.items():
        os.environ[key] = value
    import uvicorn
    import app.main as application
    from app.database import async_session_factory
    from app.models.subject import Subject
    from app.models.question import Question
    from app.models.tag import Tag
    from app.services.image_service import image_service
    from tests.test_exchange_package import sample
    application.limiter.enabled = False
    original = application.app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        async with original(app):
            if args.source:
                manifest, assets = sample()
                image = image_service.save_bytes(next(iter(assets.values())), 1, 0)
                async with async_session_factory.begin() as db:
                    for item in manifest['subjects']:
                        db.add(Subject(**item))
                        await db.flush()
                    tag = Tag(name='标签')
                    db.add(tag)
                    await db.flush()
                    for item in manifest['questions']:
                        values = {k: v for k, v in item.items() if k not in ('tags', 'images')}
                        db.add(Question(**values, images=[image], tags=[tag]))
            yield
    application.app.router.lifespan_context = lifespan
    uvicorn.run(application.app, host='127.0.0.1', port=args.port, access_log=False)


if __name__ == '__main__':
    main()
