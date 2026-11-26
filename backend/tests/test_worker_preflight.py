"""Unsupported deployment counts must fail before migrations or admin writes."""
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.services.startup_security import StartupSecurityError, validate_startup_security

SECRET = '5Rfj7mCA2pYvkw8NQd4UsZxH6EeT9BnL0GgK3WtP7Jc'


@pytest.mark.parametrize('database', ['sqlite', 'mysql'])
@pytest.mark.parametrize('environment', ['development', 'test', 'production'])
@pytest.mark.parametrize('workers', [-1, 0, 2])
def test_unsupported_count_rejected_for_every_deployment(database, environment, workers):
    config = Settings(_env_file=None, DB_TYPE=database, APP_ENV=environment,
                      APP_WORKER_COUNT=workers, SECRET_KEY=SECRET)
    with pytest.raises(StartupSecurityError, match='APP_WORKER_COUNT.*1'):
        validate_startup_security(config)


@pytest.mark.parametrize('database', ['sqlite', 'mysql'])
def test_supported_single_worker_still_passes(database):
    config = Settings(_env_file=None, DB_TYPE=database, APP_WORKER_COUNT=1, SECRET_KEY=SECRET)
    assert validate_startup_security(config) is None


@pytest.mark.parametrize('database', ['sqlite', 'mysql'])
async def test_lifespan_checks_workers_before_any_database_operation(database, monkeypatch):
    import app.main as main
    calls = []
    monkeypatch.setattr(main.settings, 'DB_TYPE', database)
    monkeypatch.setattr(main.settings, 'APP_WORKER_COUNT', 2)
    monkeypatch.setattr(main, 'setup_logging', lambda: None)
    async def forbidden(*args, **kwargs):
        calls.append('database-or-admin')
        raise AssertionError('Unsupported workers reached database operations')
    monkeypatch.setattr(main, 'init_db', forbidden)
    monkeypatch.setattr(main, 'ensure_initial_admin', forbidden)
    with pytest.raises(StartupSecurityError, match='APP_WORKER_COUNT.*1'):
        async with main.lifespan(FastAPI()):
            pytest.fail('unsupported deployment entered lifespan')
    assert calls == []
