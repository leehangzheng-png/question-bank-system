"""科目管理 API 测试。"""

import pytest


@pytest.mark.asyncio
async def test_get_subject_tree_empty(client):
    """空数据库应返回空树。"""
    resp = await client.get("/api/subjects/tree")
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"] == []


@pytest.mark.asyncio
async def test_create_subject(client, auth_headers):
    """创建科目应返回完整数据。"""
    resp = await client.post(
        "/api/subjects/",
        json={"name": "Mathematics", "parent_id": None, "sort": 0},
        headers=auth_headers,
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["name"] == "Mathematics"
    assert data["data"]["id"] > 0
    assert data["data"]["parent_id"] is None


@pytest.mark.asyncio
async def test_create_child_subject(client, auth_headers):
    """创建子科目应正确关联父科目。"""
    parent_resp = await client.post(
        "/api/subjects/",
        json={"name": "Science", "parent_id": None, "sort": 0},
        headers=auth_headers,
    )
    parent_id = parent_resp.json()["data"]["id"]

    resp = await client.post(
        "/api/subjects/",
        json={"name": "Physics", "parent_id": parent_id, "sort": 0},
        headers=auth_headers,
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["parent_id"] == parent_id


@pytest.mark.asyncio
async def test_list_subjects(client, auth_headers):
    """获取科目平铺列表（创建需要认证，读取不需要）。"""
    await client.post("/api/subjects/", json={"name": "S1", "sort": 1}, headers=auth_headers)
    await client.post("/api/subjects/", json={"name": "S2", "sort": 2}, headers=auth_headers)

    resp = await client.get("/api/subjects/")
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert len(data["data"]) == 2


@pytest.mark.asyncio
async def test_get_subject(client, auth_headers):
    """按 ID 获取单个科目。"""
    create_resp = await client.post(
        "/api/subjects/", json={"name": "English"}, headers=auth_headers
    )
    subject_id = create_resp.json()["data"]["id"]

    resp = await client.get(f"/api/subjects/{subject_id}")
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["name"] == "English"


@pytest.mark.asyncio
async def test_get_subject_not_found(client):
    """不存在的科目应返回 400。"""
    resp = await client.get("/api/subjects/99999")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_update_subject(client, auth_headers):
    """更新科目名称。"""
    create_resp = await client.post(
        "/api/subjects/", json={"name": "Old Name"}, headers=auth_headers
    )
    subject_id = create_resp.json()["data"]["id"]

    resp = await client.put(
        f"/api/subjects/{subject_id}",
        json={"name": "New Name"},
        headers=auth_headers,
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["data"]["name"] == "New Name"


@pytest.mark.asyncio
async def test_delete_subject(client, auth_headers):
    """删除科目应成功。"""
    create_resp = await client.post(
        "/api/subjects/", json={"name": "To Delete"}, headers=auth_headers
    )
    subject_id = create_resp.json()["data"]["id"]

    resp = await client.delete(
        f"/api/subjects/{subject_id}", headers=auth_headers
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0

    # 确认已删除
    get_resp = await client.get(f"/api/subjects/{subject_id}")
    assert get_resp.status_code == 404


@pytest.mark.asyncio
async def test_delete_subject_reparents_children(client, auth_headers):
    """删除父科目时，子科目的 parent_id 应置空。"""
    parent_resp = await client.post(
        "/api/subjects/", json={"name": "Parent"}, headers=auth_headers
    )
    parent_id = parent_resp.json()["data"]["id"]

    child_resp = await client.post(
        "/api/subjects/",
        json={"name": "Child", "parent_id": parent_id},
        headers=auth_headers,
    )
    child_id = child_resp.json()["data"]["id"]

    await client.delete(f"/api/subjects/{parent_id}", headers=auth_headers)

    resp = await client.get(f"/api/subjects/{child_id}")
    assert resp.json()["data"]["parent_id"] is None


@pytest.mark.asyncio
async def test_move_subject(client, auth_headers):
    """拖拽移动科目。"""
    create_resp = await client.post(
        "/api/subjects/", json={"name": "Target"}, headers=auth_headers
    )
    target_id = create_resp.json()["data"]["id"]

    resp = await client.put(
        f"/api/subjects/{target_id}/move",
        params={"sort": 5},
        headers=auth_headers,
    )
    assert resp.status_code == 200

    get_resp = await client.get(f"/api/subjects/{target_id}")
    assert get_resp.json()["data"]["sort"] == 5


@pytest.mark.asyncio
async def test_subject_tree_structure(client, auth_headers):
    """科目树应有正确的层级结构。"""
    r1 = await client.post(
        "/api/subjects/", json={"name": "Root", "sort": 0}, headers=auth_headers
    )
    root_id = r1.json()["data"]["id"]

    await client.post(
        "/api/subjects/",
        json={"name": "Child1", "parent_id": root_id},
        headers=auth_headers,
    )
    await client.post(
        "/api/subjects/",
        json={"name": "Child2", "parent_id": root_id},
        headers=auth_headers,
    )

    resp = await client.get("/api/subjects/tree")
    tree = resp.json()["data"]

    assert len(tree) == 1
    assert tree[0]["name"] == "Root"
    assert len(tree[0]["children"]) == 2


@pytest.mark.asyncio
async def test_write_requires_auth(client):
    """未认证的写操作应返回 401。"""
    resp = await client.post(
        "/api/subjects/", json={"name": "Unauthorized"}
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_invalid_token(client):
    """无效 Token 应返回 401。"""
    resp = await client.post(
        "/api/subjects/",
        json={"name": "Test"},
        headers={"Authorization": "Bearer invalid-token-here"},
    )
    assert resp.status_code == 401
