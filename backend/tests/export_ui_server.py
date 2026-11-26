"""Loopback-only browser fixture. Every path and credential belongs to its temp root."""
import argparse
from contextlib import asynccontextmanager
import os
from pathlib import Path
import shutil


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--port', type=int, required=True)
    args = parser.parse_args()
    root = Path(args.root).resolve(strict=True)
    if not (root / '.export-ui-fixture').is_file():
        raise RuntimeError('browser fixture requires its owned temporary marker')
    # The application migration config uses a relative script_location. Keep
    # cwd away from real .env/data while executing those same migration files.
    shutil.copytree(Path(__file__).resolve().parents[1] / 'alembic', root / 'alembic',
                    ignore=shutil.ignore_patterns('__pycache__'))
    for name, value in {
        'APP_ENV': 'test', 'DB_TYPE': 'sqlite', 'SQLITE_PATH': str(root / 'data' / 'test.db'),
        'UPLOAD_DIR': str(root / 'uploads'), 'BACKUP_DIR': str(root / 'backups'),
        'EXPORT_TASK_DIR': str(root / 'export_tasks'), 'LOG_DIR': str(root / 'logs'),
        'TEMPLATE_DIR': str(root / 'templates'), 'AI_API_KEY': '', 'APP_WORKER_COUNT': '1',
        'INITIAL_ADMIN_USERNAME': 'export-ui-one', 'EXPORT_TASK_OUTPUT_MB': '1',
        'MAX_EXPORT_QUESTIONS': '1000',
    }.items():
        os.environ[name] = value
    import uvicorn
    from fastapi import Depends
    import app.main as application
    from app.database import async_session_factory
    from app.dependencies import get_admin_user
    from app.models.question import Question
    from app.models.subject import Subject
    from app.models.user import User
    from app.services.auth_service import hash_password
    from app.services.export_tasks.runtime import ExportProcessRuntime

    class BrowserRuntime(ExportProcessRuntime):
        hang = False
        def _command(self, *command_args):
            command = super()._command(*command_args)
            return command + ['--probe'] if self.hang else command

    application.ExportProcessRuntime = BrowserRuntime
    application.limiter.enabled = False
    original = application.app.router.lifespan_context

    @asynccontextmanager
    async def fixture_lifespan(app):
        async with original(app):
            async with async_session_factory.begin() as db:
                db.add(Subject(id=1, name='临时测试科目', sort=0))
                db.add(User(username='export-ui-two', role='editor',
                    password_hash=hash_password(os.environ['INITIAL_ADMIN_PASSWORD'])))
                await db.flush()
                db.add_all([Question(type=1, subject_id=1, difficulty=3,
                    content=f'临时题目 {i}：$x^2+1$', options=['甲', '乙'], answer='A', images=[])
                    for i in range(1, 6)])
            yield

    application.app.router.lifespan_context = fixture_lifespan

    @application.app.post('/__test__/worker')
    async def worker(hang: bool, user=Depends(get_admin_user)):
        application.app.state.export_scheduler.runtime.hang = hang
        return {'ok': True}

    @application.app.post('/__test__/expire/{task_id}')
    async def expire(task_id: str, user=Depends(get_admin_user)):
        service = application.app.state.export_task_service
        task = await service.repository.get_owned(user.id, task_id)
        service.files.cleanup(task.id)
        return {'ok': True}

    @application.app.post('/__test__/oversize')
    async def oversize(user=Depends(get_admin_user)):
        async with async_session_factory.begin() as db:
            question = Question(type=1, subject_id=1, difficulty=3,
                content='超预算测试' * 300000, answer='A', options=['甲', '乙'], images=[])
            db.add(question)
            await db.flush()
            return {'id': question.id}

    @application.app.post('/__test__/many')
    async def many(user=Depends(get_admin_user)):
        async with async_session_factory.begin() as db:
            questions = [Question(type=1, subject_id=1, difficulty=3,
                content=f'可配置题数 {i}', answer='A', options=['甲', '乙'], images=[])
                for i in range(501)]
            db.add_all(questions)
            await db.flush()
            return {'ids': [question.id for question in questions]}

    uvicorn.run(application.app, host='127.0.0.1', port=args.port, access_log=False)


if __name__ == '__main__':
    main()
