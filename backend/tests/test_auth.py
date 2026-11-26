"""认证 API 测试。"""

import pytest


@pytest.mark.asyncio
async def test_login_success(client, test_user):
    """正确的用户名和密码应登录成功并返回 Token。"""
    resp = await client.post(
        "/api/auth/login",
        json={"username": "testadmin", "password": "test123456"},
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert "token" in data["data"]
    assert "access_token" in data["data"]["token"]
    assert data["data"]["token"]["token_type"] == "bearer"
    assert data["data"]["token"]["expires_in"] > 0
    assert data["data"]["user"]["username"] == "testadmin"
    assert data["data"]["user"]["role"] == "admin"


@pytest.mark.asyncio
async def test_login_wrong_password(client, test_user):
    """错误的密码应返回 401。"""
    resp = await client.post(
        "/api/auth/login",
        json={"username": "testadmin", "password": "wrongpassword"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_login_nonexistent_user(client):
    """不存在的用户应返回 401。"""
    resp = await client.post(
        "/api/auth/login",
        json={"username": "nonexistent", "password": "whatever"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_get_me(client, auth_headers):
    """GET /api/auth/me 应返回当前用户信息。"""
    resp = await client.get("/api/auth/me", headers=auth_headers)
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["username"] == "testadmin"
    assert data["data"]["role"] == "admin"


@pytest.mark.asyncio
async def test_get_me_no_token(client):
    """无 Token 时 GET /api/auth/me 应返回 401。"""
    resp = await client.get("/api/auth/me")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_get_me_invalid_token(client):
    """无效 Token 时应返回 401。"""
    resp = await client.get(
        "/api/auth/me",
        headers={"Authorization": "Bearer invalid.token.here"},
    )
    assert resp.status_code == 401
