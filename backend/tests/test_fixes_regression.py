"""2026-09-05 修复回归测试。

覆盖本轮修复的行为：
- 练习模式答题过程中不下发答案/解析
- 练习提交答案需属于本会话
- 分享：未验证密码时不下发题目内容；创建/删除需登录
- 题目筛选：difficulty / tag_id 支持逗号分隔多值
- 统计：overview 含 last_import_time，by-type/by-difficulty 含 percentage/label
"""

import pytest
from tests.conftest import create_test_subject


async def _create_question(client, auth_headers, subject_id: int, **overrides) -> dict:
    payload = {
        "type": 1,
        "subject_id": subject_id,
        "difficulty": 2,
        "content": "2 + 2 = ?",
        "options": ["3", "4", "5", "6"],
        "answer": "B",
        "tag_ids": [],
        **overrides,
    }
    resp = await client.post("/api/questions/", json=payload, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


# ============================================================
# 练习模式
# ============================================================

@pytest.mark.asyncio
async def test_practice_next_question_hides_answer(client, auth_headers):
    """获取下一题不应包含正确答案与解析（防作弊）。"""
    subject = await create_test_subject(client, name="P-Math", headers=auth_headers)
    await _create_question(client, auth_headers, subject["id"])

    resp = await client.post(
        "/api/v1/practice/start",
        json={"mode": "random", "filters": {"count": 5}},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    q = data["current_question"]
    assert q is not None
    assert "answer" not in q
    assert "explanation" not in q


@pytest.mark.asyncio
async def test_practice_submit_rejects_foreign_question(client, auth_headers):
    """提交不属于会话的题目 ID 应被拒绝。"""
    subject = await create_test_subject(client, name="P-Eng", headers=auth_headers)
    # sequential 模式按 ID 升序取题：count=1 时会话内必为第一道，第二道为"会话外"
    await _create_question(client, auth_headers, subject["id"], content="InSession?")
    outsider = await _create_question(client, auth_headers, subject["id"], content="Outsider?")

    resp = await client.post(
        "/api/v1/practice/start",
        json={"mode": "sequential", "filters": {"count": 1}},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    session_id = resp.json()["data"]["session"]["id"]

    # 拉走会话内唯一一题
    next_resp = await client.get(
        f"/api/v1/practice/session/{session_id}/next", headers=auth_headers,
    )
    in_session = next_resp.json()["data"]["current_question"]
    assert in_session is not None

    # 提交会话外的题目（outsider 未入会话）→ 400
    bad = await client.post(
        f"/api/v1/practice/session/{session_id}/answer",
        json={"question_id": outsider["id"], "answer": "A", "time_spent_ms": 1},
        headers=auth_headers,
    )
    assert bad.status_code == 400

    # 正常作答仍可用
    ok = await client.post(
        f"/api/v1/practice/session/{session_id}/answer",
        json={"question_id": in_session["id"], "answer": "B", "time_spent_ms": 1},
        headers=auth_headers,
    )
    assert ok.status_code == 200
    result = ok.json()["data"]
    assert result["is_correct"] is True
    assert "correct_answer" in result


@pytest.mark.asyncio
async def test_practice_submit_returns_answer_after_answer(client, auth_headers):
    """判分结果应包含 correct_answer / explanation。"""
    subject = await create_test_subject(client, name="P-His", headers=auth_headers)
    await _create_question(
        client, auth_headers, subject["id"],
        content="Who?", explanation="because",
    )

    resp = await client.post(
        "/api/v1/practice/start",
        json={"mode": "random", "filters": {"count": 1}},
        headers=auth_headers,
    )
    session_id = resp.json()["data"]["session"]["id"]
    q = resp.json()["data"]["current_question"]

    ans = await client.post(
        f"/api/v1/practice/session/{session_id}/answer",
        json={"question_id": q["id"], "answer": "A", "time_spent_ms": 1},
        headers=auth_headers,
    )
    result = ans.json()["data"]
    assert result["correct_answer"] == "B"
    assert result["explanation"] == "because"


# ============================================================
# 分享
# ============================================================

@pytest.mark.asyncio
async def test_share_locked_hides_content_until_verified(client, auth_headers):
    """密码分享在验证前不下发题目内容和答案。"""
    subject = await create_test_subject(client, name="S-Math", headers=auth_headers)
    q = await _create_question(client, auth_headers, subject["id"])

    create_resp = await client.post(
        f"/api/v1/share/{q['id']}",
        json={"password": "abc123"},
        headers=auth_headers,
    )
    assert create_resp.status_code == 200
    token = create_resp.json()["data"]["token"]

    # 未验证：仅返回 need_password 占位，无题目内容
    view_resp = await client.get(f"/api/v1/share/{token}")
    assert view_resp.status_code == 200
    view = view_resp.json()["data"]
    assert view["need_password"] is True
    assert view["content"] == ""
    assert view["answer"] == ""

    # 验证后：返回完整内容
    verify_resp = await client.post(
        f"/api/v1/share/{token}/verify",
        json={"password": "abc123"},
    )
    assert verify_resp.status_code == 200
    verified = verify_resp.json()["data"]
    assert verified["need_password"] is False
    assert verified["content"] == "2 + 2 = ?"
    assert verified["answer"] == "B"


@pytest.mark.asyncio
async def test_share_create_requires_auth(client):
    """未登录创建分享应返回 401。"""
    resp = await client.post("/api/v1/share/1", json={})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_share_delete_requires_auth(client):
    """未登录删除分享应返回 401。"""
    resp = await client.delete("/api/v1/share/some-token")
    assert resp.status_code == 401


# ============================================================
# 题目筛选（多值）
# ============================================================

@pytest.mark.asyncio
async def test_question_filter_difficulty_multi_value(client, auth_headers):
    """difficulty=1,2 逗号分隔多值筛选。"""
    subject = await create_test_subject(client, name="F-Math", headers=auth_headers)
    await _create_question(client, auth_headers, subject["id"], difficulty=1, content="easy")
    await _create_question(client, auth_headers, subject["id"], difficulty=2, content="mid")
    await _create_question(client, auth_headers, subject["id"], difficulty=5, content="hard")

    resp = await client.get("/api/v1/questions/", params={"difficulty": "1,2"})
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["total"] == 2
    assert all(item["difficulty"] in (1, 2) for item in data["items"])


@pytest.mark.asyncio
async def test_question_filter_invalid_difficulty(client):
    """非法筛选参数应返回 400 而非 500。"""
    resp = await client.get("/api/v1/questions/", params={"difficulty": "abc"})
    assert resp.status_code == 400


# ============================================================
# 统计
# ============================================================

@pytest.mark.asyncio
async def test_stats_overview_contains_last_import_time(client):
    resp = await client.get("/api/v1/stats/overview")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "last_import_time" in data
    assert data["last_import_time"] is None  # 测试库无导入记录


@pytest.mark.asyncio
async def test_stats_by_type_and_difficulty_fields(client, auth_headers):
    """by-type / by-difficulty 应包含 percentage 与 label 字段。"""
    subject = await create_test_subject(client, name="St-Math", headers=auth_headers)
    await _create_question(client, auth_headers, subject["id"])

    type_resp = await client.get("/api/v1/stats/by-type")
    type_data = type_resp.json()["data"]
    assert all("percentage" in row for row in type_data)

    diff_resp = await client.get("/api/v1/stats/by-difficulty")
    diff_data = diff_resp.json()["data"]
    assert all("percentage" in row and "label" in row for row in diff_data)


# ============================================================
# 答案归一化（API 层）
# ============================================================

@pytest.mark.asyncio
async def test_create_multi_choice_with_string_answer(client, auth_headers):
    """前端表单发送 "A,C" 字符串的多选答案，应在服务端归一化为数组。"""
    subject = await create_test_subject(client, name="N-Math", headers=auth_headers)
    resp = await client.post(
        "/api/questions/",
        json={
            "type": 2,
            "subject_id": subject["id"],
            "difficulty": 3,
            "content": "Pick two",
            "options": ["x1", "x2", "x3"],
            "answer": "A,C",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert sorted(data["answer"]) == ["A", "C"]


@pytest.mark.asyncio
async def test_create_judge_question_with_dui_answer(client, auth_headers):
    """判断题 "对" 应归一化为 true。"""
    subject = await create_test_subject(client, name="N-Phy", headers=auth_headers)
    resp = await client.post(
        "/api/questions/",
        json={
            "type": 3,
            "subject_id": subject["id"],
            "difficulty": 2,
            "content": "光速是宇宙中最快的速度",
            "answer": "对",
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["answer"] is True


# ============================================================
# 备份权限
# ============================================================

@pytest.mark.asyncio
async def test_backup_requires_auth(client):
    """未登录访问备份列表应返回 401。"""
    resp = await client.get("/api/v1/backups/", follow_redirects=False)
    assert resp.status_code == 401
