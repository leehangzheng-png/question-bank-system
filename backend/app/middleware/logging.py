"""请求日志中间件。

功能：
- 从 X-Request-ID 请求头提取或生成 UUID 作为请求追踪 ID
- 将 request_id 写入响应头 X-Request-ID
- 使用 loguru contextualize 自动绑定 request_id 到本轮所有日志
- 记录请求方法、路径、耗时、状态码
"""

from __future__ import annotations

import time
import uuid

from fastapi import Request, Response
from loguru import logger
from starlette.middleware.base import BaseHTTPMiddleware


def safe_route_path(request: Request) -> str:
    """Return the registered route template, never a client-supplied URL."""
    route = request.scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    return template if isinstance(template, str) and template.startswith("/") else "<unmatched>"


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """请求日志中间件。

    为每个请求生成/提取 request_id，绑定日志上下文，记录请求耗时。
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        # Only UUIDs are accepted from clients; arbitrary text is not a safe log field.
        raw_id = request.headers.get("X-Request-ID") or ""
        try:
            request_id = str(uuid.UUID(raw_id))
        except ValueError:
            request_id = str(uuid.uuid4())
        request.state.request_id = request_id

        # 绑定到 loguru 上下文（本轮请求所有日志自动附带）
        with logger.contextualize(request_id=request_id):
            start_time = time.perf_counter()

            try:
                # 执行后续处理
                response = await call_next(request)
            except Exception as exc:
                # 异常路径同样落日志并回写 request_id（由全局异常处理器生成 500 响应）
                elapsed_ms = (time.perf_counter() - start_time) * 1000
                logger.error(
                    "{method} {path} → 500 ({elapsed:.1f}ms) [unhandled:{error_type}]",
                    method=request.method,
                    path=safe_route_path(request),
                    elapsed=elapsed_ms,
                    error_type=type(exc).__name__,
                )
                raise

            elapsed_ms = (time.perf_counter() - start_time) * 1000

            # 写入响应头
            response.headers["X-Request-ID"] = request_id

            # 记录请求日志
            logger.info(
                "{method} {path} → {status} ({elapsed:.1f}ms)",
                method=request.method,
                path=safe_route_path(request),
                status=response.status_code,
                elapsed=elapsed_ms,
            )

            return response
