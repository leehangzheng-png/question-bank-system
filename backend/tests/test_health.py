"""健康检查 API 测试。"""

import pytest
from sqlalchemy import text

import app.database as app_database


@pytest.mark.asyncio
async def test_health_check_ok(client):
    """GET /api/health 应返回正常状态和数据库连通信息。"""
    resp = await client.get("/api/health")
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert "version" in data["data"]
    assert data["data"]["database"] == "ok"


@pytest.mark.asyncio
async def test_health_response_structure(client):
    """健康检查响应应包含所有必要字段。"""
    resp = await client.get("/api/health")
    data = resp.json()

    assert "code" in data
    assert "msg" in data
    assert "data" in data
    assert "version" in data["data"]
    assert "database" in data["data"]


@pytest.mark.asyncio
async def test_health_returns_503_when_database_probe_fails(client, monkeypatch):
    """数据库或 schema 不可探测时 readiness 必须使用 HTTP 503。"""

    class BrokenConnectionContext:
        async def __aenter__(self):
            raise RuntimeError("simulated database outage")

        async def __aexit__(self, exc_type, exc, traceback):
            return False

    class BrokenEngine:
        def connect(self):
            return BrokenConnectionContext()

    monkeypatch.setattr(app_database, "engine", BrokenEngine())

    response = await client.get("/api/health")

    assert response.status_code == 503
    assert response.json()["data"]["status"] == "unavailable"
    assert "simulated database outage" not in response.text


@pytest.mark.asyncio
async def test_health_returns_503_when_required_column_is_missing(
    client,
    test_engine,
):
    async with test_engine.begin() as connection:
        await connection.execute(
            text("ALTER TABLE backups RENAME COLUMN path TO wrong_path")
        )
    try:
        response = await client.get("/api/health")
        assert response.status_code == 503
        assert response.json()["data"]["status"] == "unavailable"
    finally:
        async with test_engine.begin() as connection:
            await connection.execute(
                text("ALTER TABLE backups RENAME COLUMN wrong_path TO path")
            )
