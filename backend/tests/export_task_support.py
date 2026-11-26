"""Explicit, migrated file database; never connects to the application's database."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from alembic import command
from alembic.config import Config
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.config import settings
from app.database import install_sqlite_foreign_keys
from app.models.question import Question
from app.models.subject import Subject
from app.models.user import User


@pytest_asyncio.fixture
async def export_db(tmp_path, monkeypatch):
    path = tmp_path / 'exports.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(path))
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / 'alembic.ini'))
    config.set_main_option('script_location', str(backend / 'alembic'))
    await asyncio.to_thread(command.upgrade, config, 'head')
    engine = create_async_engine(f'sqlite+aiosqlite:///{path}', connect_args={'timeout': 30})
    install_sqlite_foreign_keys(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory.begin() as db:
        db.add(Subject(id=1, name='测试', sort=0))
        db.add_all([User(id=i, username=f'test-{i}', password_hash='test-only', role='user') for i in range(1, 26)])
        await db.flush()
        db.add_all([Question(id=i, type=1, subject_id=1, difficulty=3, content=f'测试题 {i}', answer='A', options=['甲', '乙'], images=[]) for i in range(1, 502)])
    try:
        yield SimpleNamespace(path=path, factory=factory, engine=engine)
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def export_runtime(export_db, tmp_path, monkeypatch):
    """Opt-in real runtime; never installed for the global in-memory fixture."""
    from app.main import app
    from app.services.export_tasks.service import ExportTaskService
    from tests.export_scheduler_support import setup_scheduler
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    environment.service = ExportTaskService(environment.repository, export_db.factory,
        environment.files, environment.coordinator, environment.scheduler.limits)
    monkeypatch.setattr(app.state, 'export_scheduler', environment.scheduler, raising=False)
    monkeypatch.setattr(app.state, 'export_task_service', environment.service, raising=False)
    await environment.scheduler.start()
    try:
        yield environment
    finally:
        await environment.scheduler.shutdown()
