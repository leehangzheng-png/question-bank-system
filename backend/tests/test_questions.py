"""题目管理 API 测试。"""

import pytest

from app.models.question import Question
from tests.conftest import create_test_subject, create_test_tag


@pytest.mark.asyncio
async def test_list_questions_empty(client):
    """空数据库应返回空题目列表。"""
    resp = await client.get("/api/questions/")
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["items"] == []
    assert data["data"]["total"] == 0


@pytest.mark.asyncio
async def test_create_question(client, auth_headers):
    """创建题目应返回完整数据。"""
    subject = await create_test_subject(client, name="Math", headers=auth_headers)

    resp = await client.post(
        "/api/questions/",
        json={
            "type": 1,
            "subject_id": subject["id"],
            "difficulty": 3,
            "content": "What is 1+1?",
            "options": ["1", "2", "3", "4"],
            "answer": "2",
            "tag_ids": [],
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["type"] == 1
    assert data["data"]["content"] == "What is 1+1?"
    assert data["data"]["subject_name"] == "Math"


@pytest.mark.asyncio
async def test_create_question_with_tags(client, auth_headers):
    """创建带标签的题目。"""
    subject = await create_test_subject(client, name="Science", headers=auth_headers)
    tag = await create_test_tag(client, name="Hard", headers=auth_headers)

    resp = await client.post(
        "/api/questions/",
        json={
            "type": 1,
            "subject_id": subject["id"],
            "difficulty": 5,
            "content": "Hard question",
            "options": ["A", "B"],
            "answer": "A",
            "tag_ids": [tag["id"]],
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200

    data = resp.json()
    assert len(data["data"]["tags"]) == 1
    assert data["data"]["tags"][0]["name"] == "Hard"


@pytest.mark.asyncio
async def test_create_question_invalid_subject(client, auth_headers):
    """使用不存在的科目 ID 创建题目应返回 400。"""
    resp = await client.post(
        "/api/questions/",
        json={
            "type": 1,
            "subject_id": 99999,
            "difficulty": 3,
            "content": "Test",
            "options": ["A", "B"],
            "answer": "A",
            "tag_ids": [],
        },
        headers=auth_headers,
    )
    assert resp.status_code in (400, 404)


@pytest.mark.asyncio
async def test_get_question(client, auth_headers):
    """按 ID 获取题目详情。"""
    subject = await create_test_subject(client, headers=auth_headers)
    create_resp = await client.post(
        "/api/questions/",
        json={
            "type": 2,
            "subject_id": subject["id"],
            "difficulty": 4,
            "content": "Select all correct",
            "options": ["A", "B", "C"],
            "answer": ["A", "C"],
            "explanation": "Because...",
            "tag_ids": [],
        },
        headers=auth_headers,
    )
    q_id = create_resp.json()["data"]["id"]

    resp = await client.get(f"/api/questions/{q_id}")
    assert resp.status_code == 200

    data = resp.json()
    assert data["code"] == 0
    assert data["data"]["type"] == 2
    assert data["data"]["difficulty"] == 4
    assert data["data"]["explanation"] == "Because..."
    assert data["data"]["answer"] == ["A", "C"]


@pytest.mark.asyncio
async def test_get_question_not_found(client):
    """不存在的题目应返回 400。"""
    resp = await client.get("/api/questions/99999")
    assert resp.status_code in (400, 404)


@pytest.mark.asyncio
async def test_update_question(client, auth_headers):
    """更新题目内容。"""
    subject = await create_test_subject(client, headers=auth_headers)
    create_resp = await client.post(
        "/api/questions/",
        json={
            "type": 1,
            "subject_id": subject["id"],
            "difficulty": 3,
            "content": "Old content",
            "options": ["A", "B"],
            "answer": "A",
            "tag_ids": [],
        },
        headers=auth_headers,
    )
    q_id = create_resp.json()["data"]["id"]

    resp = await client.put(
        f"/api/questions/{q_id}",
        json={"content": "New content", "difficulty": 5},
        headers=auth_headers,
    )
    assert resp.status_code == 200

    data = resp.json()
    assert data["data"]["content"] == "New content"
    assert data["data"]["difficulty"] == 5


@pytest.mark.asyncio
async def test_delete_question(client, auth_headers):
    """删除题目应成功。"""
    subject = await create_test_subject(client, headers=auth_headers)
    create_resp = await client.post(
        "/api/questions/",
        json={
            "type": 1,
            "subject_id": subject["id"],
            "difficulty": 3,
            "content": "To delete",
            "options": ["A", "B"],
            "answer": "A",
            "tag_ids": [],
        },
        headers=auth_headers,
    )
    q_id = create_resp.json()["data"]["id"]

    resp = await client.delete(
        f"/api/questions/{q_id}", headers=auth_headers
    )
    assert resp.status_code == 200

    # 确认已删除
    get_resp = await client.get(f"/api/questions/{q_id}")
    assert get_resp.status_code == 404


@pytest.mark.asyncio
async def test_batch_delete(client, auth_headers):
    """批量删除题目。"""
    subject = await create_test_subject(client, headers=auth_headers)

    ids = []
    for i in range(3):
        resp = await client.post(
            "/api/questions/",
            json={
                "type": 1,
                "subject_id": subject["id"],
                "difficulty": 3,
                "content": f"Question {i}",
                "options": ["A", "B"],
                "answer": "A",
                "tag_ids": [],
            },
            headers=auth_headers,
        )
        ids.append(resp.json()["data"]["id"])

    resp = await client.post(
        "/api/questions/batch-delete",
        json={"ids": ids},
        headers=auth_headers,
    )
    assert resp.status_code == 200

    data = resp.json()
    assert "3" in data["msg"]

    list_resp = await client.get("/api/questions/")
    assert list_resp.json()["data"]["total"] == 0


@pytest.mark.asyncio
async def test_pagination(client, auth_headers):
    """分页参数应正确生效。"""
    subject = await create_test_subject(client, headers=auth_headers)

    for i in range(5):
        await client.post(
            "/api/questions/",
            json={
                "type": 1,
                "subject_id": subject["id"],
                "difficulty": 3,
                "content": f"Page test {i}",
                "options": ["A", "B"],
                "answer": "A",
                "tag_ids": [],
            },
            headers=auth_headers,
        )

    resp = await client.get("/api/questions/?page=1&page_size=2")
    data = resp.json()
    assert data["code"] == 0
    assert len(data["data"]["items"]) == 2
    assert data["data"]["total"] == 5
    assert data["data"]["page"] == 1

    resp = await client.get("/api/questions/?page=3&page_size=2")
    data = resp.json()
    assert len(data["data"]["items"]) == 1


@pytest.mark.asyncio
async def test_filter_by_type(client, auth_headers):
    """按题型筛选应正确过滤。"""
    subject = await create_test_subject(client, headers=auth_headers)

    await client.post(
        "/api/questions/",
        json={
            "type": 1, "subject_id": subject["id"],
            "difficulty": 3, "content": "Single choice",
            "options": ["A", "B"], "answer": "A", "tag_ids": [],
        },
        headers=auth_headers,
    )
    await client.post(
        "/api/questions/",
        json={
            "type": 2, "subject_id": subject["id"],
            "difficulty": 3, "content": "Multi choice",
            "options": ["A", "B", "C"], "answer": ["A", "B"], "tag_ids": [],
        },
        headers=auth_headers,
    )

    resp = await client.get("/api/questions/?type=2")
    data = resp.json()
    assert data["data"]["total"] == 1
    assert data["data"]["items"][0]["type"] == 2


@pytest.mark.asyncio
async def test_filter_by_difficulty(client, auth_headers):
    """按难度筛选应正确过滤。"""
    subject = await create_test_subject(client, headers=auth_headers)

    await client.post(
        "/api/questions/",
        json={
            "type": 1, "subject_id": subject["id"],
            "difficulty": 1, "content": "Easy",
            "options": ["A", "B"], "answer": "A", "tag_ids": [],
        },
        headers=auth_headers,
    )
    await client.post(
        "/api/questions/",
        json={
            "type": 1, "subject_id": subject["id"],
            "difficulty": 5, "content": "Hard",
            "options": ["A", "B"], "answer": "A", "tag_ids": [],
        },
        headers=auth_headers,
    )

    resp = await client.get("/api/questions/?difficulty=5")
    data = resp.json()
    assert data["data"]["total"] == 1


@pytest.mark.asyncio
async def test_search_keyword(client, auth_headers):
    """关键词搜索应正确匹配。"""
    subject = await create_test_subject(client, headers=auth_headers)

    await client.post(
        "/api/questions/",
        json={
            "type": 1, "subject_id": subject["id"],
            "difficulty": 3, "content": "What is Python?",
            "options": ["Language", "Snake"], "answer": "Language", "tag_ids": [],
        },
        headers=auth_headers,
    )
    await client.post(
        "/api/questions/",
        json={
            "type": 1, "subject_id": subject["id"],
            "difficulty": 3, "content": "What is Java?",
            "options": ["Coffee", "Island"], "answer": "Coffee", "tag_ids": [],
        },
        headers=auth_headers,
    )

    resp = await client.get("/api/questions/?keyword=Python")
    data = resp.json()
    assert data["data"]["total"] == 1
    assert "Python" in data["data"]["items"][0]["content"]


@pytest.mark.asyncio
async def test_write_requires_auth(client):
    """未认证的写操作应返回 401。"""
    resp = await client.post(
        "/api/questions/",
        json={
            "type": 1, "subject_id": 1, "difficulty": 3,
            "content": "Test", "options": ["A"], "answer": "A", "tag_ids": [],
        },
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_list_truncates_by_default_and_with_detail_returns_whole_stem(client, auth_headers):
    """列表默认只给前 100 字；组卷需要看全题，用 with_detail=true 取完整题干与选项。

    这条对应「组卷时看不到完整题目」的根因：不是前端截断 CSS，而是接口只返回 100 字。
    """
    subject = await create_test_subject(client, name="Detail", headers=auth_headers)
    long_stem = "题干" * 80  # 160 字，必然被默认列表截断
    created = await client.post("/api/questions/", json={
        "type": 1, "subject_id": subject["id"], "difficulty": 3, "content": long_stem,
        "options": ["选项甲", "选项乙", "选项丙", "选项丁"], "answer": "A",
    }, headers=auth_headers)
    assert created.status_code == 200, created.text
    question_id = created.json()["data"]["id"]

    brief = (await client.get("/api/questions/", params={"page_size": 50})).json()["data"]["items"]
    row = next(item for item in brief if item["id"] == question_id)
    assert len(row["content"]) == 100
    assert row["options"] is None, "默认列表不该带上选项，否则每页响应会明显变大"

    detailed = (await client.get("/api/questions/",
        params={"page_size": 50, "with_detail": "true"})).json()["data"]["items"]
    full = next(item for item in detailed if item["id"] == question_id)
    assert full["content"] == long_stem
    assert full["options"] == ["选项甲", "选项乙", "选项丙", "选项丁"]


@pytest.mark.asyncio
async def test_list_returns_images_only_with_detail(client, auth_headers, db_session):
    """组卷卡片要按题面里的 {{img:N}} 原位显示原图：with_detail 才带回 images。

    默认列表仍保持轻量（images=None）；否则每页 50 行会多背一整套图片路径。
    """
    subject = await create_test_subject(client, name="Figure", headers=auth_headers)
    created = await client.post("/api/questions/", json={
        "type": 4, "subject_id": subject["id"], "difficulty": 3,
        "content": "如图，求 x 的值", "answer": "1",
    }, headers=auth_headers)
    assert created.status_code == 200, created.text
    question_id = created.json()["data"]["id"]

    # 直接落库：走上传校验造真图与本用例无关，这里只验证列表响应是否带回 images
    images = [f"q/{question_id}/figure.png"]
    question = await db_session.get(Question, question_id)
    assert question is not None
    question.content = "如图 {{img:0}}，求 x 的值"
    question.images = images
    await db_session.flush()

    brief = (await client.get("/api/questions/", params={"page_size": 50})).json()["data"]["items"]
    row = next(item for item in brief if item["id"] == question_id)
    assert row["images"] is None, "默认列表不该带上图片路径"

    detailed = (await client.get("/api/questions/",
        params={"page_size": 50, "with_detail": "true"})).json()["data"]["items"]
    full = next(item for item in detailed if item["id"] == question_id)
    assert full["images"] == images
