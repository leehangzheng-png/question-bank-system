"""数据库引擎与会话管理。

- SQLite 使用 aiosqlite 驱动
- MySQL 使用 aiomysql 驱动
- 提供 FastAPI 依赖注入式异步 session
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from fastapi import Request
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import settings
from app.database_errors import is_database_busy
from app.exceptions import ServiceUnavailableError


class Base(DeclarativeBase):
    """SQLAlchemy 声明式基类。

    所有 ORM 模型继承自此基类。
    """

    def dict(self) -> dict[str, Any]:
        """将模型实例转为字典（不含内部状态属性）。"""
        return {
            c.name: getattr(self, c.name)
            for c in self.__table__.columns
        }


def install_sqlite_foreign_keys(target_engine: AsyncEngine) -> None:
    """Enable and verify SQLite foreign keys for every new DBAPI connection."""

    @event.listens_for(target_engine.sync_engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA foreign_keys")
            if cursor.fetchone()[0] != 1:
                raise RuntimeError("SQLite foreign-key enforcement is unavailable")
        finally:
            cursor.close()


# 异步引擎（echo=DEBUG 时打印 SQL）
# SQLite 文件数据库不支持连接池参数
_engine_kwargs: dict[str, Any] = {"echo": settings.DEBUG}
if settings.DB_TYPE == "mysql":
    _engine_kwargs.update(pool_size=5, max_overflow=10)
engine = create_async_engine(settings.database_url, **_engine_kwargs)
if settings.DB_TYPE == "sqlite":
    install_sqlite_foreign_keys(engine)

# 异步 session 工厂
async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def commit_before_response(request: Request) -> None:
    """在响应发出前提交本请求的事务。

    FastAPI 的依赖善后（`yield` 之后的代码）跑在响应**已经发出之后**。
    像"数据库繁忙"这种提交期错误因此只能变成"客户端已收到 200、数据却没落库"，
    在 Starlette 1.x 里还会直接抛 "response already started"。
    路由层在返回 Response 之前调用本函数，把提交挪到发送之前；
    依赖善后仍是兜底（此时 `in_transaction()` 已为假，不会重复提交）。
    """
    session = getattr(request.state, 'db_session', None)
    if session is None or not session.in_transaction():
        return
    try:
        await session.commit()
    except OperationalError as exc:
        await session.rollback()
        if is_database_busy(exc):
            raise ServiceUnavailableError('数据库繁忙，请稍后使用原提交重试') from exc
        raise


async def get_db(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖注入：获取数据库会话。

    用法:
        @app.get("/items")
        async def list_items(db: AsyncSession = Depends(get_db)):
            ...
    """
    async with async_session_factory() as session:
        request.state.db_session = session
        try:
            yield session
            # A flush may clear new/dirty/deleted while the transaction still
            # contains writes. Commit any active transaction; skip unused sessions.
            if session.in_transaction():
                await session.commit()
        except OperationalError as exc:
            await session.rollback()
            if is_database_busy(exc):
                raise ServiceUnavailableError('数据库繁忙，请稍后使用原提交重试') from exc
            raise
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def init_db() -> None:
    """通过 Alembic 迁移初始化/升级数据库。

    生产环境推荐使用 Alembic 迁移管理增量变更。
    SQLite 需显式启用外键约束（默认关闭）。

    任意环境迁移或结构校验失败均拒绝启动，不自动补表掩盖部分迁移。
    """
    import asyncio
    import logging
    from pathlib import Path

    logger = logging.getLogger("database")

    async with engine.begin() as conn:
        if settings.DB_TYPE == "sqlite":
            if (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one() != 1:
                raise RuntimeError("SQLite foreign-key enforcement is unavailable")

    try:
        from app.migration_config import alembic_config
        from alembic import command as alembic_command

        ini_path = Path(__file__).resolve().parent.parent / "alembic.ini"
        if not ini_path.exists():
            raise FileNotFoundError(f"alembic.ini 未找到: {ini_path}")

        # Alembic 命令是同步的，通过 to_thread 在单独线程执行
        def _do_upgrade() -> None:
            alembic_cfg = alembic_config(ini_path, settings.database_url)
            alembic_command.upgrade(alembic_cfg, "head")

        await asyncio.to_thread(_do_upgrade)
        from app.services.schema_readiness import require_database_schema
        from app.services.sqlite_restore import resolve_alembic_head
        expected_revision = await asyncio.to_thread(resolve_alembic_head, ini_path, settings.database_url)
        async with engine.connect() as conn:
            await conn.run_sync(require_database_schema, expected_revision)
        logger.info("数据库迁移完成 (Alembic upgrade head)")

    except Exception:
        logger.exception("数据库迁移或结构校验失败，拒绝启动；请先备份并在副本中审计")
        raise


async def close_db() -> None:
    """释放数据库引擎资源。"""
    await engine.dispose()
