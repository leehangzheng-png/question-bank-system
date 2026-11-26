"""试卷访问控制回归测试。"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.paper import Paper
from app.models.user import User
from app.services.auth_service import create_access_token, hash_password


async def _create_paper(client: AsyncClient, headers: dict[str, str]) -> int:
    response = await client.post(
        "/api/v1/papers/",
        json={"title": "Owner paper", "question_ids_order": []},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["id"]


@pytest_asyncio.fixture
async def other_user_headers(db_session: AsyncSession) -> dict[str, str]:
    """创建与 auth_headers 对应用户不同的普通用户。"""
    user = User(
        username="paper-other-user",
        password_hash=hash_password("test123456"),
        role="user",
    )
    db_session.add(user)
    await db_session.flush()
    return {
        "Authorization": "Bearer " + create_access_token(
            data={"sub": user.username, "role": user.role},
        )
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("get", "/api/v1/papers/", None),
        ("post", "/api/v1/papers/", {"title": "Anonymous", "question_ids_order": []}),
        ("get", "/api/v1/papers/1", None),
        ("put", "/api/v1/papers/1", {"title": "Anonymous"}),
        ("delete", "/api/v1/papers/1", None),
        ("post", "/api/v1/papers/1/add-questions", {"items": [{"qid": 1, "score": 5}]}),
        ("post", "/api/v1/papers/1/remove-questions", {"qids": [1]}),
        ("post", "/api/v1/papers/1/reorder", {"items": [{"qid": 1, "score": 5}]}),
        ("post", "/api/v1/papers/1/export", {"format": "pdf"}),
    ],
)
async def test_all_paper_endpoints_require_auth(client, method, path, payload):
    """试卷的所有读取、写入和导出端点都必须拒绝匿名请求。"""
    response = await client.request(method, path, json=payload)
    assert response.status_code == 401, response.text


@pytest.mark.asyncio
async def test_create_paper_assigns_current_user(
    client, auth_headers, test_user: User, db_session: AsyncSession,
):
    """创建试卷必须显式归属到当前认证用户。"""
    paper_id = await _create_paper(client, auth_headers)
    paper = await db_session.scalar(select(Paper).where(Paper.id == paper_id))
    assert paper is not None
    assert paper.user_id == test_user.id


@pytest.mark.asyncio
async def test_paper_list_is_scoped_to_current_user(
    client, auth_headers, other_user_headers,
):
    """用户只能在列表中看到自己的试卷。"""
    await _create_paper(client, auth_headers)

    owner_response = await client.get("/api/v1/papers/", headers=auth_headers)
    assert owner_response.status_code == 200
    assert owner_response.json()["data"]["total"] == 1

    other_response = await client.get("/api/v1/papers/", headers=other_user_headers)
    assert other_response.status_code == 200
    assert other_response.json()["data"]["total"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path_suffix", "payload"),
    [
        ("get", "", None),
        ("put", "", {"title": "Hijacked"}),
        ("delete", "", None),
        ("post", "/add-questions", {"items": [{"qid": 1, "score": 5}]}),
        ("post", "/remove-questions", {"qids": [1]}),
        ("post", "/reorder", {"items": [{"qid": 1, "score": 5}]}),
        ("post", "/export", {"format": "pdf"}),
    ],
)
async def test_other_user_cannot_access_or_modify_paper(
    client, auth_headers, other_user_headers, method, path_suffix, payload,
):
    """另一用户不能读取、修改、删除或导出不属于自己的试卷。"""
    paper_id = await _create_paper(client, auth_headers)
    response = await client.request(
        method,
        f"/api/v1/papers/{paper_id}{path_suffix}",
        json=payload,
        headers=other_user_headers,
    )
    assert response.status_code in (403, 404), response.text
