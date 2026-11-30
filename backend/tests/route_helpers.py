"""测试用的路由枚举助手。

FastAPI 0.165 起 `include_router` 是惰性的：`app.routes` 里放的是
`_IncludedRouter` 代理，真正的 `APIRoute` 在它的 `original_router` 里，
且内层 path 不带前缀（前缀记在 `include_context.prefix`）。
"""
from __future__ import annotations


def iter_api_routes(application):
    """逐个产出真正的路由对象（展开惰性 include）。"""
    for route in application.routes:
        context = getattr(route, 'include_context', None)
        if context is None:
            yield route
            continue
        for inner in route.original_router.routes:
            yield inner


def registered_paths(application) -> set[str]:
    """已注册的完整路径（含前缀）。"""
    paths = set()
    for route in application.routes:
        context = getattr(route, 'include_context', None)
        if context is None:
            paths.add(route.path)
            continue
        for inner in route.original_router.routes:
            paths.add(context.prefix + inner.path)
    return paths
