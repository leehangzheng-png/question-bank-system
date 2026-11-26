"""A head marker alone cannot prove grading/import/share safety barriers."""
import sqlite3
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

import app.database as database
from app.config import settings
from app.database import Base
from app.exceptions import MigrationAuditRequiredError
from app.main import app
from app.services.sqlite_restore import resolve_alembic_head

INDEXES = [
    ('practice_answers', 'uq_practice_answer_session_question', 'session_id,question_id'),
    ('practice_answers', 'uq_practice_answer_session_submission', 'session_id,submission_id'),
    ('imports', 'uq_imports_smart_doc_session_id', 'smart_doc_session_id'),
    ('imports', 'uq_imports_smart_text_draft_id', 'smart_text_draft_id'),
]
CASES = [f'{index}:{kind}' for index in range(4) for kind in ('missing', 'nonunique', 'partial')]
CASES += ['fk_target', 'fk_action', 'fk_missing']


@pytest_asyncio.fixture
async def head_database(tmp_path, monkeypatch):
    path = tmp_path / 'head.db'
    engine = create_async_engine(f'sqlite+aiosqlite:///{path}')
    database.install_sqlite_foreign_keys(engine)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    head = resolve_alembic_head(Path(__file__).resolve().parents[1] / 'alembic.ini', str(engine.url))
    with sqlite3.connect(path) as connection:
        connection.execute('CREATE TABLE alembic_version (version_num TEXT NOT NULL)')
        connection.execute('INSERT INTO alembic_version VALUES (?)', (head,))
        connection.execute('CREATE TABLE sentinel (value TEXT NOT NULL)')
        connection.execute("INSERT INTO sentinel VALUES ('keep-me')")
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(path))
    monkeypatch.setattr(settings, 'APP_ENV', 'production')
    monkeypatch.setattr(database, 'engine', engine)
    try:
        yield path
    finally:
        await engine.dispose()


def damage(path, case):
    with sqlite3.connect(path) as connection:
        if not case.startswith('fk_'):
            index, kind = case.split(':')
            table, name, columns = INDEXES[int(index)]
            connection.execute(f'DROP INDEX {name}')
            if kind != 'missing':
                unique, suffix = ('UNIQUE ', ' WHERE id > 0') if kind == 'partial' else ('', '')
                connection.execute(f'CREATE {unique}INDEX {name} ON {table} ({columns}){suffix}')
        else:
            sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='share_links'").fetchone()[0]
            clause = 'FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE SET NULL'
            assert clause in sql
            if case == 'fk_target':
                sql = sql.replace(clause, clause.replace('users (id)', 'users (user_id)'))
            elif case == 'fk_action':
                sql = sql.replace(clause, clause.replace('SET NULL', 'CASCADE'))
            else:
                sql = sql.replace(', \n\t' + clause, '')
                assert clause not in sql
            connection.execute('DROP TABLE share_links')
            connection.execute(sql)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', CASES)
async def test_head_schema_drift_blocks_startup_and_readiness(head_database, case):
    damage(head_database, case)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/api/health')
    assert response.status_code == 503
    assert response.json()['data']['status'] == 'unavailable'
    assert 'keep-me' not in response.text
    assert 'Traceback' not in response.text
    with pytest.raises(MigrationAuditRequiredError):
        await database.init_db()
    with sqlite3.connect(head_database) as connection:
        assert connection.execute('SELECT value FROM sentinel').fetchall() == [('keep-me',)]


@pytest.mark.asyncio
async def test_valid_head_schema_starts_and_reports_ready(head_database):
    await database.init_db()
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/api/v1/health')
    assert response.status_code == 200
    assert response.json()['data']['status'] == 'ready'
