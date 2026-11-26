"""测试夹具 — 内存 SQLite + 异步 HTTP 客户端 + 认证。

每个测试函数独立获取：
- 全新的 SQLite 内存数据库（表结构通过 create_all 创建）
- 覆盖 get_db 依赖注入的 FastAPI app
- 带 base_url 的 httpx.AsyncClient
- 认证 token 夹具（用于写操作测试）
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import app.database as app_database
from app.database import Base, get_db
from app.main import app
from app.models.user import User
from app.services.auth_service import hash_password, create_access_token
from app.services.sqlite_restore import resolve_alembic_head

# ------------------------------------------------------------
# 测试数据库 URL（SQLite 内存模式）
# ------------------------------------------------------------
TEST_DATABASE_URL = "sqlite+aiosqlite://"

# 测试用户常量
TEST_USERNAME = "testadmin"
TEST_PASSWORD = "test123456"


@pytest.fixture(autouse=True)
def configured_import_default(monkeypatch):
    """Legacy test fixtures explicitly provision Subject 1 as their import default.

    Production has no implicit default. Missing/default-target contract tests
    override this setting to exercise the unconfigured state.
    """
    from app.config import settings
    monkeypatch.setattr(settings, 'IMPORT_DEFAULT_SUBJECT_ID', 1)
    # 新建题目会调度一次后台判档；测试里默认关掉，避免每个建题用例都去打真实模型。
    # 需要覆盖自动判档的用例自己 monkeypatch 这个开关或直接调 judge_one。
    monkeypatch.setattr(settings, 'DIFFICULTY_AUTO_JUDGE', False)

# ------------------------------------------------------------
# 会话级别的 engine 和 sessionmaker
# ------------------------------------------------------------


@pytest.fixture(scope="session")
def anyio_backend():
    """pytest-asyncio 使用 anyio 后端。"""
    return "asyncio"


@pytest_asyncio.fixture(scope="session")
async def test_engine():
    """测试专用的异步 SQLAlchemy 引擎（session 级别复用）。"""
    engine = create_async_engine(
        TEST_DATABASE_URL,
        echo=False,
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        revision = resolve_alembic_head(
            Path(__file__).resolve().parents[1] / "alembic.ini",
            TEST_DATABASE_URL,
        )
        await conn.execute(
            text("CREATE TABLE alembic_version(version_num TEXT NOT NULL)")
        )
        await conn.execute(
            text("INSERT INTO alembic_version VALUES (:revision)"),
            {"revision": revision},
        )

    yield engine

    await engine.dispose()


@pytest_asyncio.fixture
async def db_session(test_engine) -> AsyncGenerator[AsyncSession, None]:
    """每个测试独立的数据库 session。

    使用嵌套事务回滚实现测试隔离：测试结束后回滚所有变更。
    """
    async_session = async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async with test_engine.connect() as conn:
        # 开启事务
        trans = await conn.begin()
        session = async_session(bind=conn)

        # 启用 SQLite 外键约束
        await conn.execute(text("PRAGMA foreign_keys = ON"))

        try:
            yield session
        finally:
            await session.close()
            # 回滚事务，确保测试间数据隔离
            await trans.rollback()


@pytest_asyncio.fixture
async def client(
    db_session: AsyncSession,
    test_engine,
    monkeypatch,
) -> AsyncGenerator[AsyncClient, None]:
    """httpx AsyncClient（无需认证）。

    覆盖数据库依赖注入，测试后回滚。
    """

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(app_database, "engine", test_engine)

    # Legacy public-boundary tests share an externally owned transaction.
    # AI's real short-session/auth isolation has separate file-DB regressions.
    from app.dependencies import AIIdentity, get_ai_identity, security, _load_current_user
    from app.api import analyze, solve, semantic_search

    async def _ai_identity(credentials=Depends(security)):
        user = await _load_current_user(credentials, db_session)
        return AIIdentity(user_id=user.id, username=user.username, role=user.role)

    @asynccontextmanager
    async def _ai_session():
        yield db_session

    app.dependency_overrides[get_ai_identity] = _ai_identity
    monkeypatch.setattr(analyze, "async_session_factory", _ai_session)
    monkeypatch.setattr(solve, "async_session_factory", _ai_session)
    monkeypatch.setattr(semantic_search, "async_session_factory", _ai_session)

    transport = ASGITransport(app=app)
    base_url = "http://test"

    async with AsyncClient(transport=transport, base_url=base_url) as ac:
        yield ac

    app.dependency_overrides.clear()


# ------------------------------------------------------------
# 认证夹具
# ------------------------------------------------------------

@pytest_asyncio.fixture
async def test_user(db_session: AsyncSession) -> User:
    """创建测试用管理员用户（每个测试独立，事务回滚）。"""
    user = User(
        username=TEST_USERNAME,
        password_hash=hash_password(TEST_PASSWORD),
        role="admin",
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    return user


@pytest_asyncio.fixture
async def auth_headers(test_user: User) -> dict[str, str]:
    """返回认证测试用户的 Bearer Token 请求头。"""
    token = create_access_token(
        data={"sub": test_user.username, "role": test_user.role}
    )
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------
# 辅助函数（接受可选的认证 headers）
# ------------------------------------------------------------


async def create_test_subject(
    client: AsyncClient,
    name: str = "Test Subject",
    headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> dict:
    """快速创建测试科目（需要认证）。"""
    resp = await client.post(
        "/api/subjects/",
        json={"name": name, "parent_id": None, "sort": 0, **kwargs},
        headers=headers,
    )
    assert resp.status_code == 200, f"创建科目失败: {resp.status_code} {resp.text}"
    data = resp.json()
    assert data["code"] == 0
    return data["data"]


async def create_test_tag(
    client: AsyncClient,
    name: str = "Test Tag",
    headers: dict[str, str] | None = None,
) -> dict:
    """快速创建测试标签（需要认证）。"""
    resp = await client.post(
        "/api/tags/",
        json={"name": name},
        headers=headers,
    )
    assert resp.status_code == 200, f"创建标签失败: {resp.status_code} {resp.text}"
    data = resp.json()
    assert data["code"] == 0
    return data["data"]


async def create_test_question(
    client: AsyncClient,
    subject_id: int,
    content: str = "What is the answer?",
    headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> dict:
    """快速创建测试题目（需要认证）。"""
    payload: dict[str, Any] = {
        "type": 1,
        "subject_id": subject_id,
        "difficulty": 3,
        "content": content,
        "options": ["A", "B", "C", "D"],
        "answer": "A",
        "tag_ids": [],
        **kwargs,
    }
    resp = await client.post("/api/questions/", json=payload, headers=headers)
    assert resp.status_code == 200, f"创建题目失败: {resp.status_code} {resp.text}"
    data = resp.json()
    assert data["code"] == 0
    return data["data"]
