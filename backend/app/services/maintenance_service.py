"""单进程数据库维护闸门。"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass


HEALTH_PATHS = frozenset({"/api/health", "/api/v1/health"})
_BACKUP_CREATE_PATH = re.compile(r"^/api(?:/v1)?/backups/?$")
_RESTORE_PATH = re.compile(r"^/api(?:/v1)?/backups/[^/]+/restore/?$")
_DATABASE_OPERATION_REASONS = frozenset({"backup_create", "backup_restore"})
_request_root_task: ContextVar[asyncio.Task[object] | None] = ContextVar(
    "maintenance_request_root_task",
    default=None,
)


class MaintenanceRejected(RuntimeError):
    """维护已占用进程，普通请求不能进入。"""


class MaintenanceConflict(RuntimeError):
    """另一个数据库操作已持有预约或维护租约。"""


class BatchImportConflict(MaintenanceConflict):
    """A manual database operation cannot start while a batch import is running."""


class MaintenanceDrainTimeout(RuntimeError):
    """在配置时限内未能排空既有请求。"""


@dataclass
class MaintenanceLease:
    """维护所有者可用来锁存不可恢复状态的租约。"""

    coordinator: "MaintenanceCoordinator"

    def hold_unavailable(self, reason: str) -> None:
        self.coordinator.hold_unavailable(reason)


@dataclass
class BatchLease:
    """One running batch import; manual backup/restore must not overlap it.

    The owner is filled by the batch task itself. The batch task may run its own
    periodic backup points, while every other task is rejected with
    MaintenanceConflict until the lease is released.
    """

    coordinator: "MaintenanceCoordinator"
    batch_id: str
    owner: asyncio.Task[object] | None = None

    async def adopt(self) -> None:
        await self.coordinator._adopt_batch(self)

    async def release(self) -> None:
        await self.coordinator._release_batch(self)


class MaintenanceCoordinator:
    """跟踪 HTTP 任务，并提供不排队的独占维护窗口。"""

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._active_tasks: set[asyncio.Task[object]] = set()
        self._background_tasks: set[asyncio.Task[object]] = set()
        self._owner: asyncio.Task[object] | None = None
        self._lease_task: asyncio.Task[object] | None = None
        self._reservation_task: asyncio.Task[object] | None = None
        self._reservation_id: str | None = None
        self._reservation_reason: str | None = None
        self._maintenance_reason: str | None = None
        self._unavailable_reason: str | None = None
        self._active_batch: BatchLease | None = None

    @property
    def active_requests(self) -> int:
        return len(self._active_tasks)

    @property
    def active_background_tasks(self) -> int:
        return len(self._background_tasks)

    @property
    def has_active_batch(self) -> bool:
        return self._active_batch is not None

    @property
    def background_admission_paused(self) -> bool:
        return self._reservation_task is not None or self.is_maintenance

    @asynccontextmanager
    async def background_scope(self, label: str) -> AsyncIterator[None]:
        """Admission shares the reservation lock; occupancy lasts through commit."""
        task = asyncio.current_task()
        if task is None or not label:
            raise RuntimeError('后台工作必须在有标识的 asyncio 任务中运行')
        async with self._condition:
            if self.background_admission_paused:
                raise MaintenanceRejected('后台工作已暂停')
            if task in self._background_tasks:
                raise RuntimeError('后台工作作用域不能嵌套')
            self._background_tasks.add(task)
        try:
            yield
        finally:
            async with self._condition:
                self._background_tasks.discard(task)
                self._condition.notify_all()

    @property
    def is_maintenance(self) -> bool:
        return self._owner is not None or self._unavailable_reason is not None

    @property
    def is_unavailable(self) -> bool:
        return self._unavailable_reason is not None

    @property
    def reason(self) -> str | None:
        return self._unavailable_reason or self._maintenance_reason

    @asynccontextmanager
    async def request_scope(
        self,
        method: str,
        path: str,
    ) -> AsyncIterator[None]:
        """准入并跟踪一个 HTTP 请求，维护期间拒绝新流量。"""

        if path in HEALTH_PATHS:
            yield
            return

        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("维护闸门只能在 asyncio 任务中使用")

        async with self._condition:
            if self._unavailable_reason is not None:
                raise MaintenanceRejected(self._unavailable_reason)
            if self._owner is not None:
                is_operation_route = method.upper() == "POST" and (
                    _BACKUP_CREATE_PATH.fullmatch(path)
                    or _RESTORE_PATH.fullmatch(path)
                )
                if is_operation_route:
                    raise MaintenanceConflict("已有数据库操作正在执行")
                raise MaintenanceRejected(self._maintenance_reason or "系统维护中")
            self._active_tasks.add(task)

        context_token = _request_root_task.set(task)
        try:
            yield
        finally:
            _request_root_task.reset(context_token)
            async with self._condition:
                self._active_tasks.discard(task)
                self._condition.notify_all()

    async def begin_batch(self, batch_id: str) -> BatchLease:
        """Claim a running batch import before its task is spawned.

        The claim shares the condition lock with reserve_operation/enter, so a
        manual backup either sees the batch or the batch sees the reservation;
        there is no check-then-act window between them.
        """

        if not isinstance(batch_id, str) or not batch_id:
            raise ValueError("batch_id must be a non-empty string")
        async with self._condition:
            if self._unavailable_reason is not None:
                raise MaintenanceRejected(self._unavailable_reason)
            if (self._owner is not None or self._reservation_task is not None
                    or self._active_batch is not None):
                raise MaintenanceConflict("已有数据库操作或批量导入正在执行")
            lease = BatchLease(self, batch_id)
            self._active_batch = lease
            self._condition.notify_all()
            return lease

    async def _adopt_batch(self, lease: BatchLease) -> None:
        async with self._condition:
            if self._active_batch is not lease:
                raise RuntimeError("批量导入租约已失效")
            if lease.owner is not None:
                raise RuntimeError("批量导入租约已被认领")
            lease.owner = asyncio.current_task()
            self._condition.notify_all()

    async def _release_batch(self, lease: BatchLease) -> None:
        async with self._condition:
            if self._active_batch is lease:
                self._active_batch = None
                self._condition.notify_all()

    @asynccontextmanager
    async def reserve_operation(self, reason: str) -> AsyncIterator[str]:
        """不排队地预留一次已知数据库操作并返回审计标识。"""

        if reason not in _DATABASE_OPERATION_REASONS:
            raise ValueError("不支持的数据库操作类型")

        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("维护闸门只能在 asyncio 任务中使用")
        async with self._condition:
            if self._unavailable_reason is not None:
                raise MaintenanceRejected(self._unavailable_reason)
            if (self._active_batch is not None
                    and self._active_batch.owner is not task):
                raise BatchImportConflict("批量导入进行中，请结束后再执行备份或恢复")
            if self._reservation_task is not None or self._owner is not None:
                raise MaintenanceConflict("已有数据库操作正在执行")
            operation_id = uuid.uuid4().hex
            self._reservation_task = task
            self._reservation_id = operation_id
            self._reservation_reason = reason

        try:
            yield operation_id
        finally:
            async with self._condition:
                if self._reservation_task is task:
                    self._reservation_task = None
                    self._reservation_id = None
                    self._reservation_reason = None
                    self._condition.notify_all()

    @asynccontextmanager
    async def reserve_restore(self) -> AsyncIterator[str]:
        """临时兼容别名；后续调用方迁移到通用数据库操作预约。"""

        async with self.reserve_operation("backup_restore") as operation_id:
            yield operation_id

    @asynccontextmanager
    async def enter(
        self,
        reason: str,
        drain_timeout: float,
    ) -> AsyncIterator[MaintenanceLease]:
        """不排队地取得维护权，拒绝新流量并等待其他请求退出。"""

        lease_task = asyncio.current_task()
        if lease_task is None:
            raise RuntimeError("维护闸门只能在 asyncio 任务中使用")
        owner_task = _request_root_task.get() or lease_task

        async with self._condition:
            if self._unavailable_reason is not None:
                raise MaintenanceRejected(self._unavailable_reason)
            if (self._active_batch is not None
                    and self._active_batch.owner is not lease_task):
                raise BatchImportConflict("批量导入进行中，请结束后再执行备份或恢复")
            if self._owner is not None:
                raise MaintenanceConflict("已有数据库操作正在执行")
            if (
                self._reservation_task is not None
                and self._reservation_task is not lease_task
            ):
                raise MaintenanceConflict("已有数据库操作正在执行")
            self._owner = owner_task
            self._lease_task = lease_task
            self._maintenance_reason = reason
            self._condition.notify_all()

        try:
            try:
                async with asyncio.timeout(drain_timeout):
                    async with self._condition:
                        await self._condition.wait_for(
                            lambda: not (self._active_tasks - {owner_task}) and not self._background_tasks
                        )
            except TimeoutError as exc:
                raise MaintenanceDrainTimeout(
                    f"等待在途请求结束超时: {drain_timeout:g}s"
                ) from exc

            yield MaintenanceLease(self)
        finally:
            async with self._condition:
                if self._lease_task is lease_task:
                    self._owner = None
                    self._lease_task = None
                    if self._unavailable_reason is None:
                        self._maintenance_reason = None
                    self._condition.notify_all()

    def hold_unavailable(self, reason: str) -> None:
        """回滚无法建立有效数据库时锁存不可用状态，直至进程重启。"""

        task = asyncio.current_task()
        if task is None or (self._lease_task is not task and task not in self._background_tasks):
            raise RuntimeError("只有当前维护租约所有者或后台作用域可以锁存不可用状态")
        self._unavailable_reason = reason
        self._maintenance_reason = reason


maintenance_coordinator = MaintenanceCoordinator()
