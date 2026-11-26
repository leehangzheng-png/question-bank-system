"""Test-only actual application startup in a copied temporary backend."""
import asyncio
import json
from sqlalchemy import select, func
from app.config import settings
from app.database import async_session_factory
from app.main import app, lifespan, health_check
from app.models.subject import Subject
from app.models.user import User


async def main():
    async with lifespan(app):
        health = await health_check()
        async with async_session_factory() as db:
            subjects = await db.scalar(select(func.count()).select_from(Subject))
            users = await db.scalar(select(func.count()).select_from(User))
        result = {'database': str(settings.sqlite_db_path), 'uploads': settings.UPLOAD_DIR,
            'backups': settings.BACKUP_DIR, 'logs': settings.LOG_DIR,
            'templates': settings.TEMPLATE_DIR, 'tasks': settings.EXPORT_TASK_DIR,
            'env_files': [str(path) for path in settings.env_file_paths],
            'name': settings.APP_NAME, 'subjects': subjects, 'users': users, 'health': health}
    print('DEP07_RESULT ' + json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
