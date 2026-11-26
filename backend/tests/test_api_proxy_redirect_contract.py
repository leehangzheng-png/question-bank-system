"""Collection API paths must not redirect a same-origin browser to the backend."""

from pathlib import Path

import pytest


FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


@pytest.mark.parametrize(
    ("module", "old_path"),
    [
        ("questions.ts", "'/questions'"),
        ("questions.ts", "'/semantic-search'"),
        ("subjects.ts", "'/subjects'"),
        ("tags.ts", "'/tags'"),
        ("papers.ts", "'/papers'"),
    ],
)
def test_frontend_uses_canonical_collection_paths(module, old_path):
    source = (FRONTEND / "src" / "api" / module).read_text(encoding="utf-8")
    assert old_path not in source
    assert old_path[:-1] + "/'" in source


def test_development_proxy_preserves_browser_host():
    source = (FRONTEND / "vite.config.ts").read_text(encoding="utf-8")
    assert "changeOrigin: false" in source
    assert "changeOrigin: true" not in source


@pytest.mark.parametrize("origin", ["http://localhost:3000", "http://127.0.0.1:3000"])
@pytest.mark.parametrize(
    ("method", "path", "expected_status"),
    [
        ("GET", "/api/questions/", 200),
        ("POST", "/api/questions/", 401),
        ("POST", "/api/images/upload/1", 401),
    ],
)
@pytest.mark.asyncio
async def test_canonical_routes_do_not_redirect_across_origins(
    client, origin, method, path, expected_status,
):
    response = await client.request(
        method,
        path,
        headers={"Origin": origin},
        follow_redirects=False,
    )
    assert response.status_code == expected_status
    assert "location" not in response.headers
    assert response.headers["access-control-allow-origin"] == origin
