"""维护模式纯 ASGI 中间件。"""

from __future__ import annotations

from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.services.maintenance_service import (
    HEALTH_PATHS,
    MaintenanceConflict,
    MaintenanceCoordinator,
    MaintenanceRejected,
    maintenance_coordinator,
)


class MaintenanceModeMiddleware:
    """在维护期间拒绝新 HTTP 流量，并跟踪已准入请求至响应结束。"""

    def __init__(
        self,
        app: ASGIApp,
        coordinator: MaintenanceCoordinator = maintenance_coordinator,
    ) -> None:
        self.app = app
        self.coordinator = coordinator

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http" or scope.get("path") in HEALTH_PATHS:
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        method = str(scope.get("method", "GET"))
        try:
            async with self.coordinator.request_scope(method, path):
                await self.app(scope, receive, send)
        except MaintenanceConflict as exc:
            await self._send_rejection(
                scope,
                receive,
                send,
                status_code=409,
                code="database_operation_in_progress",
                message=str(exc),
            )
        except MaintenanceRejected as exc:
            await self._send_rejection(
                scope,
                receive,
                send,
                status_code=503,
                code="maintenance_mode",
                message=str(exc),
            )

    @staticmethod
    async def _send_rejection(
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        status_code: int,
        code: str,
        message: str,
    ) -> None:
        state: dict[str, Any] = scope.get("state", {})
        request_id = str(state.get("request_id", "-"))
        response = JSONResponse(
            status_code=status_code,
            content={
                "code": code,
                "msg": message,
                "data": None,
                "request_id": request_id,
            },
        )
        await response(scope, receive, send)
