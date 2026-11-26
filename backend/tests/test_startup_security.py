"""SEC-01 startup credential and deployment safety regressions."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
import yaml

import app.main as app_main
from app.config import Settings
from app.database import Base
from app.models.user import User
from app.services.auth_service import hash_password, verify_password
from app.services.startup_security import (
    StartupSecurityError,
    ensure_initial_admin,
    validate_startup_security,
)


@pytest_asyncio.fixture
async def security_session_factory(tmp_path: Path):
    database_path = (tmp_path / "startup-security.db").as_posix()
    engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"SECRET_KEY": "change-this-to-a-random-secret-key"},
        {"SECRET_KEY": "too-short"},
        {"SECRET_KEY": "a" * 64},
        {"SECRET_KEY": " " * 64},
    ],
)
def test_production_rejects_implicit_known_or_short_jwt_secrets(overrides) -> None:
    """Removing production secret enforcement must make this test fail."""

    config = Settings(_env_file=None, APP_ENV="production", **overrides)

    with pytest.raises(StartupSecurityError, match="SECRET_KEY"):
        validate_startup_security(config)


def test_production_accepts_explicit_high_entropy_jwt_secret() -> None:
    """Overly broad production rejection must make this test fail."""

    config = Settings(
        _env_file=None,
        APP_ENV="production",
        SECRET_KEY="5Rfj7mCA2pYvkw8NQd4UsZxH6EeT9BnL0GgK3WtP7Jc",
    )

    assert validate_startup_security(config) is None


def test_production_accepts_secret_supplied_by_environment(monkeypatch) -> None:
    """The Compose-provided environment value must count as explicit."""

    monkeypatch.setenv(
        "SECRET_KEY", "5Rfj7mCA2pYvkw8NQd4UsZxH6EeT9BnL0GgK3WtP7Jc"
    )
    config = Settings(_env_file=None, APP_ENV="production")

    assert "SECRET_KEY" in config.model_fields_set
    assert validate_startup_security(config) is None


def test_development_uses_a_fresh_strong_runtime_secret_by_default() -> None:
    """Restoring the old fixed development secret must make this test fail."""

    first = Settings(_env_file=None)
    second = Settings(_env_file=None)

    assert len(first.SECRET_KEY) >= 32
    assert len(second.SECRET_KEY) >= 32
    assert first.SECRET_KEY != second.SECRET_KEY


def test_blank_initial_password_is_treated_as_not_configured() -> None:
    """Treating Compose's empty optional value as a password must fail."""

    config = Settings(_env_file=None, INITIAL_ADMIN_PASSWORD="")

    assert config.INITIAL_ADMIN_PASSWORD is None


@pytest.mark.parametrize(
    "password",
    ["admin123456", "short", "change-me-now"],
)
def test_initial_admin_password_rejects_public_or_short_values(password: str) -> None:
    """Weakening the one-time password policy must make this test fail."""

    config = Settings(_env_file=None, INITIAL_ADMIN_PASSWORD=password)

    with pytest.raises(StartupSecurityError, match="INITIAL_ADMIN_PASSWORD"):
        validate_startup_security(config)


def test_initial_admin_password_rejects_bcrypt_truncation() -> None:
    """An overlong UTF-8 password must not share a bcrypt hash with its prefix."""

    config = Settings(_env_file=None, INITIAL_ADMIN_PASSWORD="多" * 25)

    with pytest.raises(StartupSecurityError, match="INITIAL_ADMIN_PASSWORD"):
        validate_startup_security(config)


def test_initial_admin_username_rejects_whitespace_only() -> None:
    """The first administrator may not be created with an empty username."""

    config = Settings(
        _env_file=None,
        INITIAL_ADMIN_USERNAME="   ",
        INITIAL_ADMIN_PASSWORD="qB7!Pj4#nV9@xM2$kR6%",
    )

    with pytest.raises(StartupSecurityError, match="INITIAL_ADMIN_USERNAME"):
        validate_startup_security(config)


@pytest.mark.asyncio
async def test_empty_database_without_initial_password_fails_closed(
    security_session_factory,
) -> None:
    """Reintroducing an automatic known administrator must make this test fail."""

    config = Settings(_env_file=None)

    with pytest.raises(StartupSecurityError, match="INITIAL_ADMIN_PASSWORD"):
        await ensure_initial_admin(security_session_factory, config)

    async with security_session_factory() as session:
        count = await session.scalar(select(func.count()).select_from(User))
    assert count == 0


@pytest.mark.asyncio
async def test_secure_initial_admin_is_created_once_without_logging_password(
    security_session_factory,
) -> None:
    """Logging credentials or recreating the account must make this test fail."""

    password = "qB7!Pj4#nV9@xM2$kR6%"
    config = Settings(
        _env_file=None,
        INITIAL_ADMIN_USERNAME="bootstrap-admin",
        INITIAL_ADMIN_PASSWORD=password,
    )
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), format="{message}")
    try:
        assert await ensure_initial_admin(security_session_factory, config) is True
        restart_config = Settings(_env_file=None)
        assert (
            await ensure_initial_admin(security_session_factory, restart_config)
            is False
        )
    finally:
        logger.remove(sink_id)

    async with security_session_factory() as session:
        admins = list(
            (
                await session.scalars(
                    select(User).where(User.role == "admin").order_by(User.id)
                )
            ).all()
        )
    assert [admin.username for admin in admins] == ["bootstrap-admin"]
    assert verify_password(password, admins[0].password_hash) is True
    assert password not in "".join(messages)


@pytest.mark.asyncio
async def test_legacy_default_admin_requires_one_time_password_rotation(
    security_session_factory,
) -> None:
    """An existing public default credential must not survive an upgrade."""

    async with security_session_factory() as session:
        session.add(
            User(
                username="admin",
                password_hash=hash_password("admin123456"),
                role="admin",
            )
        )
        await session.commit()

    with pytest.raises(StartupSecurityError, match="INITIAL_ADMIN_PASSWORD"):
        await ensure_initial_admin(security_session_factory, Settings(_env_file=None))

    replacement = "nV8!cQ4#rT2@wY6$uP9%"
    rotation_config = Settings(
        _env_file=None,
        INITIAL_ADMIN_PASSWORD=replacement,
    )
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), format="{message}")
    try:
        assert await ensure_initial_admin(security_session_factory, rotation_config) is False
    finally:
        logger.remove(sink_id)
    assert replacement not in "".join(messages)
    assert await ensure_initial_admin(
        security_session_factory, Settings(_env_file=None)
    ) is False

    async with security_session_factory() as session:
        admin = await session.scalar(select(User).where(User.username == "admin"))
    assert admin is not None
    assert verify_password(replacement, admin.password_hash) is True
    assert verify_password("admin123456", admin.password_hash) is False


@pytest.mark.asyncio
async def test_lifespan_rejects_weak_production_config_before_database_init(
    monkeypatch,
) -> None:
    """Moving validation after database mutation must make this test fail."""

    weak = Settings(
        _env_file=None,
        APP_ENV="production",
        SECRET_KEY="change-this-to-a-random-secret-key",
    )
    init_called = False

    async def forbidden_init() -> None:
        nonlocal init_called
        init_called = True

    monkeypatch.setattr(app_main, "settings", weak)
    monkeypatch.setattr(app_main, "setup_logging", lambda: nullcontext())
    monkeypatch.setattr(app_main, "init_db", forbidden_init)

    with pytest.raises(StartupSecurityError, match="SECRET_KEY"):
        async with app_main.lifespan(FastAPI()):
            pytest.fail("weak production configuration entered application lifespan")

    assert init_called is False


def test_default_compose_keeps_backend_internal_and_requires_production_secret() -> None:
    """Publishing the backend or omitting required security inputs must fail."""

    compose_path = Path(__file__).resolve().parents[2] / "docker-compose.yml"
    compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    backend = compose["services"]["backend"]
    environment = set(backend["environment"])

    assert "ports" not in backend
    assert backend["expose"] == ["8000"]
    assert "APP_ENV=production" in environment
    assert "SECRET_KEY=${SECRET_KEY:?Set SECRET_KEY to a random value}" in environment
    assert "INITIAL_ADMIN_PASSWORD=${INITIAL_ADMIN_PASSWORD:-}" in environment
