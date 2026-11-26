"""导出调度器的健壮性：数据库瞬时不可用不许把它打死。

本机实测：一次正式批量导入期间 SQLite 被锁，调度器 _loop 捕获 OperationalError 后直接 return，
/api/health 从此永远 503 unavailable（is_ready 恒 False），只能重启进程。健康检查与"服务可用"
的语义都建立在"调度器还活着"上，所以这类瞬时错误必须重试而不是退出。
"""
import asyncio

import pytest
import sqlalchemy.exc

from tests.export_scheduler_support import setup_scheduler
from tests.export_task_support import export_db  # noqa: F401 - pytest 需要它在本模块可见


@pytest.mark.asyncio
async def test_scheduler_survives_transient_operational_error(export_db, tmp_path, monkeypatch):
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)
    calls = {'count': 0}
    original = environment.repository.claim_next

    async def flaky(generation, now):
        calls['count'] += 1
        # 调度器的 _db 自己会重试 3 次 SQLAlchemyError；要让它真正冒到 _loop，
        # 必须连续失败 3 次以上，否则这个用例什么都钉不住（第一版就是这样假绿）。
        if calls['count'] <= 3:
            raise sqlalchemy.exc.OperationalError(
                'SELECT 1', {}, Exception('database is locked'))
        return await original(generation, now)

    monkeypatch.setattr(environment.repository, 'claim_next', flaky)
    await environment.scheduler.start()
    try:
        assert environment.scheduler.is_ready
        async with asyncio.timeout(20):
            while calls['count'] < 4:
                await asyncio.sleep(0.1)
        assert environment.scheduler.is_ready, '瞬时数据库错误之后调度器必须仍然可用'
        assert environment.scheduler.unavailable_reason is None
    finally:
        await environment.scheduler.shutdown()
    assert calls['count'] >= 4


@pytest.mark.asyncio
async def test_scheduler_still_stops_on_unexpected_errors(export_db, tmp_path, monkeypatch):
    """非数据库类的未知异常仍然停手并标记不可用——重试只针对可恢复的数据库错误。"""
    environment = setup_scheduler(export_db, tmp_path, monkeypatch)

    async def broken(generation, now):
        raise RuntimeError('unexpected')

    monkeypatch.setattr(environment.repository, 'claim_next', broken)
    await environment.scheduler.start()
    try:
        async with asyncio.timeout(10):
            while environment.scheduler.is_ready:
                await asyncio.sleep(0.05)
        assert environment.scheduler.unavailable_reason == 'RuntimeError'
    finally:
        await environment.scheduler.shutdown()
