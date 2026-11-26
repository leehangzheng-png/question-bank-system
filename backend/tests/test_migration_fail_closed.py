"""Migration errors must not be masked by production create_all fallback."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

import app.database as app_database
from app.config import settings


@pytest.mark.asyncio
@pytest.mark.parametrize('environment', ['production', 'development', 'test'])
@pytest.mark.parametrize('partial_ddl', [False, True])
async def test_production_migration_failure_preserves_existing_sqlite_schema(
    tmp_path, monkeypatch, environment, partial_ddl,
):
    db_path = tmp_path / "existing.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    app_database.install_sqlite_foreign_keys(engine)
    async with engine.begin() as connection:
        await connection.execute(text("CREATE TABLE sentinel (value TEXT NOT NULL)"))
        await connection.execute(text("INSERT INTO sentinel VALUES ('keep-me')"))

    monkeypatch.setattr(app_database, "engine", engine)
    monkeypatch.setattr(settings, "DB_TYPE", "sqlite")
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_path))
    monkeypatch.setattr(settings, "APP_ENV", environment)

    def failed_upgrade(*_args, **_kwargs):
        if partial_ddl:
            import sqlite3
            with sqlite3.connect(db_path) as connection:
                connection.execute('CREATE TABLE interrupted_ddl (id INTEGER PRIMARY KEY)')
        raise RuntimeError("synthetic migration failure")

    monkeypatch.setattr("alembic.command.upgrade", failed_upgrade)
    try:
        with pytest.raises(RuntimeError, match="synthetic migration failure"):
            await app_database.init_db()

        async with engine.connect() as connection:
            rows = (await connection.execute(text("SELECT value FROM sentinel"))).all()
            tables = (await connection.execute(text(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ))).scalars().all()
        assert rows == [("keep-me",)]
        assert tables == (["interrupted_ddl", "sentinel"] if partial_ddl else ["sentinel"])
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_interrupted_receipt_migration_refuses_blind_retry(tmp_path, monkeypatch):
    import asyncio
    import sqlite3
    from pathlib import Path
    from alembic import command, op
    from app.migration_config import alembic_config
    from app.exceptions import MigrationAuditRequiredError

    path = tmp_path / 'interrupted.db'
    monkeypatch.setattr(settings, 'DB_TYPE', 'sqlite')
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(path))
    config = alembic_config(Path(__file__).resolve().parents[1] / 'alembic.ini')
    await asyncio.to_thread(command.upgrade, config, 'b1c3d5e7f9a0')
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sentinel (value TEXT NOT NULL)")
        db.execute("INSERT INTO sentinel VALUES ('keep-me')")
    original = op.add_column

    def interrupted(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('injected failure after first real DDL')

    with monkeypatch.context() as scope:
        scope.setattr(op, 'add_column', interrupted)
        with pytest.raises(RuntimeError, match='first real DDL'):
            await asyncio.to_thread(command.upgrade, config, 'head')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('b1c3d5e7f9a0',)
        columns = {row[1] for row in db.execute('PRAGMA table_info(practice_answers)')}
        assert 'submission_id' in columns and 'submission_hash' not in columns
        before = db.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall()
    with pytest.raises(MigrationAuditRequiredError, match='manual audit'):
        await asyncio.to_thread(command.upgrade, config, 'head')
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT sql FROM sqlite_master ORDER BY name').fetchall() == before
        assert db.execute('SELECT value FROM sentinel').fetchall() == [('keep-me',)]
