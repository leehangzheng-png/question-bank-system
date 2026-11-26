"""Bounded password work, isolated from asyncio's shared I/O executor."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Lock
from typing import Callable, TypeVar

from app.exceptions import ServiceUnavailableError

T = TypeVar("T")


class PasswordWorkPool:
    """Admit at most max_workers jobs; cancelled waiters do not free running jobs."""

    def __init__(self, max_workers: int = 2):
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="password")
        self._slots = BoundedSemaphore(max_workers)
        self._lock = Lock()
        self._closed = False

    async def run(self, operation: Callable[..., T], *args) -> T:
        with self._lock:
            if self._closed or not self._slots.acquire(blocking=False):
                raise ServiceUnavailableError("密码服务繁忙，请稍后重试")
            try:
                future = self._executor.submit(operation, *args)
            except BaseException:
                self._slots.release()
                raise
            # asyncio cancellation can finish the waiter while bcrypt is still
            # running. Only the actual concurrent future owns this slot.
            future.add_done_callback(lambda _: self._slots.release())
        return await asyncio.wrap_future(future)

    async def shutdown(self) -> None:
        with self._lock:
            self._closed = True
        await asyncio.to_thread(self._executor.shutdown, wait=True, cancel_futures=True)


_pool: PasswordWorkPool | None = None
_pool_lock = Lock()


async def run_password_work(operation: Callable[..., T], *args) -> T:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = PasswordWorkPool()
        pool = _pool
    return await pool.run(operation, *args)


async def shutdown_password_workers() -> None:
    global _pool
    with _pool_lock:
        pool = _pool
    if pool is not None:
        await pool.shutdown()
        with _pool_lock:
            if _pool is pool:
                _pool = None
