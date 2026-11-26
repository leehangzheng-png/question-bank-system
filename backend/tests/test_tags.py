"""标签管理 API 测试。"""

import pytest


@pytest.mark.asyncio
async def test_list_tags_empty(client):
    """空数据库应返回空标签列表。"""
    resp = await client.get("/api/tags/")
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"] == []


@pytest.mark.asyncio
async def test_create_tag(client, auth_headers):
    """创建标签应返回完整数据。"""
    resp = await client.post(
        "/api/tags/", json={"name": "Important"}, headers=auth_headers
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["name"] == "Important"
    assert data["data"]["id"] > 0


@pytest.mark.asyncio
async def test_create_duplicate_tag(client, auth_headers):
    """重复标签名应返回 400 错误。"""
    await client.post("/api/tags/", json={"name": "Unique"}, headers=auth_headers)

    resp = await client.post(
        "/api/tags/", json={"name": "Unique"}, headers=auth_headers
    )
    assert resp.status_code == 409
    assert "已存在" in resp.json()["msg"]


@pytest.mark.asyncio
async def test_get_tag(client, auth_headers):
    """按 ID 获取标签。"""
    create_resp = await client.post(
        "/api/tags/", json={"name": "Test"}, headers=auth_headers
    )
    tag_id = create_resp.json()["data"]["id"]

    resp = await client.get(f"/api/tags/{tag_id}")
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["name"] == "Test"


@pytest.mark.asyncio
async def test_get_tag_not_found(client):
    """不存在的标签应返回 400。"""
    resp = await client.get("/api/tags/99999")
    assert resp.status_code in (404, 409)


@pytest.mark.asyncio
async def test_update_tag(client, auth_headers):
    """更新标签名称。"""
    create_resp = await client.post(
        "/api/tags/", json={"name": "Old"}, headers=auth_headers
    )
    tag_id = create_resp.json()["data"]["id"]

    resp = await client.put(
        f"/api/tags/{tag_id}",
        json={"name": "New"},
        headers=auth_headers,
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["data"]["name"] == "New"


@pytest.mark.asyncio
async def test_update_tag_duplicate(client, auth_headers):
    """更新为已存在的标签名应返回 400。"""
    await client.post(
        "/api/tags/", json={"name": "Existing"}, headers=auth_headers
    )
    create_resp = await client.post(
        "/api/tags/", json={"name": "Another"}, headers=auth_headers
    )
    tag_id = create_resp.json()["data"]["id"]

    resp = await client.put(
        f"/api/tags/{tag_id}",
        json={"name": "Existing"},
        headers=auth_headers,
    )
    assert resp.status_code in (404, 409)


@pytest.mark.asyncio
async def test_delete_tag(client, auth_headers):
    """删除标签应成功。"""
    create_resp = await client.post(
        "/api/tags/", json={"name": "ToDelete"}, headers=auth_headers
    )
    tag_id = create_resp.json()["data"]["id"]

    resp = await client.delete(f"/api/tags/{tag_id}", headers=auth_headers)
    assert resp.status_code == 200

    # 确认已删除
    get_resp = await client.get(f"/api/tags/{tag_id}")
    assert get_resp.status_code == 404


@pytest.mark.asyncio
async def test_list_tags_ordered(client, auth_headers):
    """标签列表应按创建时间倒序排列。"""
    await client.post("/api/tags/", json={"name": "First"}, headers=auth_headers)
    import asyncio
    await asyncio.sleep(0.05)  # 确保时间戳不同
    await client.post("/api/tags/", json={"name": "Second"}, headers=auth_headers)

    resp = await client.get("/api/tags/")
    tags = resp.json()["data"]

    assert len(tags) == 2
    # 倒序：后创建的在前
    assert tags[0]["name"] == "Second"
    assert tags[1]["name"] == "First"


@pytest.mark.asyncio
async def test_write_requires_auth(client):
    """未认证的写操作应返回 401。"""
    resp = await client.post("/api/tags/", json={"name": "Unauthorized"})
    assert resp.status_code == 401
