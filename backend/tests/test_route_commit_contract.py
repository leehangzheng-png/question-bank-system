"""提交必须在响应发出之前完成——这条契约要覆盖到每一个 HTTP 路由。

背景：FastAPI 的依赖善后（`get_db` 里 `yield` 之后）跑在响应**已经发出之后**。
提交若留在善后里，"数据库繁忙"就会变成"客户端收到 200、数据却没落库"，
Starlette 1.x 还会抛 `response already started`。修复靠 `CommitRoute`，
而它是按 router 显式挂上去的：**新加 router 忘了带 route_class 就会静默退化**。
"""
from fastapi.routing import APIRoute

from app.api.route_commit import CommitRoute
from app.main import app
from tests.route_helpers import iter_api_routes


def test_every_api_route_commits_before_the_response_is_sent():
    offenders = sorted({
        route.path
        for route in iter_api_routes(app)
        if isinstance(route, APIRoute) and not isinstance(route, CommitRoute)
    })
    assert offenders == [], (
        '这些路由会在响应发出之后才提交（数据库繁忙时会变成 200 却没落库）：'
        f'{offenders}'
    )
