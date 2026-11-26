"""Alembic 迁移环境配置 — 支持异步 SQLAlchemy。

从 app.config.settings 动态读取数据库 URL，支持 SQLite / MySQL。
使用 run_async 包装迁移以兼容 create_async_engine。
"""

import asyncio
from logging.config import fileConfig
from pathlib import Path
import sys

# Do not use prepend_sys_path: the pinned Alembic splits Windows drive letters
# and spaces. This path is an intact filesystem value, independent of the CWD.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context

# ------------------------------------------------------------
# Alembic 配置对象
# ------------------------------------------------------------
config = context.config

# 日志配置
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# ------------------------------------------------------------
# 导入 ORM 元数据（供 autogenerate 使用）
# ------------------------------------------------------------
from app.database import Base                          # noqa: E402
from app.models import (                               # noqa: E402, F401
    Subject,
    Tag,
    Question,
    QuestionTag,
    ImportRecord,
    Backup,
    User,
    Paper,
    ShareLink,
    PracticeSession,
    PracticeAnswer,
)

target_metadata = Base.metadata

# ------------------------------------------------------------
# 从应用配置动态读取数据库 URL
# ------------------------------------------------------------
from app.config import settings                        # noqa: E402

db_url = settings.database_url
config.set_main_option("sqlalchemy.url", db_url.replace('%', '%%'))


def run_migrations_offline() -> None:
    """离线模式：生成 SQL 脚本而不连接数据库。

    需要设定 context 的 URL 和 literal_binds。
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection):
    """在给定的同步连接上执行迁移。"""
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """在线模式：连接真实数据库并执行迁移。

    使用异步引擎，通过 run_sync 委托给同步连接执行。
    """
    connectable = create_async_engine(
        db_url,
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
