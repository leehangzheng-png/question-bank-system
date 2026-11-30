"""提交在响应发出之前完成的路由基类。

Starlette 1.x 起，FastAPI 的依赖善后（`get_db` 里 `yield` 之后那段）跑在响应
已经发给客户端之后；提交期的"数据库繁忙"因此会变成"已回 200 却没落库"，
并在 Starlette 里升级成 `RuntimeError: response already started`。
把提交提前到路由返回 Response 之前，既恢复 503 契约，也让失败可见。
"""
from __future__ import annotations

from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.responses import Response

from app.database import commit_before_response


class CommitRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handle(request: Request) -> Response:
            response = await original(request)
            await commit_before_response(request)
            return response

        return handle
