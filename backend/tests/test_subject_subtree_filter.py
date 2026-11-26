"""科目子树筛选：题挂在叶子时，选父节点必须能筛到子孙的题。

这条能力是"数学 → 年级 → 教材章"这棵树能用起来的前提：现有筛选是
`Question.subject_id == 值` 的精确匹配（repositories/question_filters.py），
题挂叶子后点「数学」或「八年级」会一条都出不来。四个读路径必须同一条判据：
列表、练习选题、导出选题、语义扫描；其中导出侧只能信服务端算出的子树，
不能信客户端传来的 id 列表。
"""
import pytest
import sqlalchemy as sa

from app.models.question import Question
from app.models.subject import Subject
from app.schemas.question_filter import QuestionFilter
from app.schemas.export_task import ExportSelection
from app.services.export_tasks.selection import resolve_export_ids
from app.services.subject_service import subject_service, subtree_ids

pytestmark = pytest.mark.asyncio


async def build_tree(client, auth_headers):
    """数学 → 八年级 → {16 二次根式, 17 勾股定理}，每章各 1 题。"""
    from tests.conftest import create_test_question, create_test_subject

    math = await create_test_subject(client, "数学", auth_headers)
    grade8 = await create_test_subject(client, "八年级", auth_headers, parent_id=math["id"])
    ch16 = await create_test_subject(client, "16 二次根式", auth_headers, parent_id=grade8["id"])
    ch17 = await create_test_subject(client, "17 勾股定理", auth_headers, parent_id=grade8["id"])
    other = await create_test_subject(client, "物理", auth_headers)
    q16 = await create_test_question(client, ch16["id"], "16 章的题", auth_headers)
    q17 = await create_test_question(client, ch17["id"], "17 章的题", auth_headers)
    qphy = await create_test_question(client, other["id"], "不属于数学的题", auth_headers)
    return {"math": math, "grade8": grade8, "ch16": ch16, "ch17": ch17,
            "other": other, "q16": q16, "q17": q17, "qphy": qphy}


async def list_ids(client, subject_id):
    response = await client.get("/api/questions/", params={"subject_id": subject_id, "page_size": 50})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["code"] == 0, payload
    return {item["id"] for item in payload["data"]["items"]}, payload["data"]["total"]


async def test_list_by_root_subject_includes_all_descendants(client, auth_headers):
    tree = await build_tree(client, auth_headers)
    ids, total = await list_ids(client, tree["math"]["id"])
    assert ids == {tree["q16"]["id"], tree["q17"]["id"]}, ids
    assert total == 2


async def test_list_by_middle_subject_includes_only_its_subtree(client, auth_headers):
    tree = await build_tree(client, auth_headers)
    ids, _total = await list_ids(client, tree["grade8"]["id"])
    assert ids == {tree["q16"]["id"], tree["q17"]["id"]}


async def test_list_by_leaf_subject_stays_exact(client, auth_headers):
    tree = await build_tree(client, auth_headers)
    ids, total = await list_ids(client, tree["ch16"]["id"])
    assert ids == {tree["q16"]["id"]} and total == 1


async def test_practice_selection_follows_the_same_subtree(client, auth_headers):
    """练习选题不能比列表窄，否则同一个筛选条件在两个页面给出不同题数。"""
    tree = await build_tree(client, auth_headers)
    response = await client.post("/api/practice/start", headers=auth_headers,
                                 json={"mode": "sequential",
                                       "filters": {"subject_id": tree["math"]["id"]}})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["code"] == 0, payload
    assert payload["data"]["session"]["total_questions"] == 2, payload["data"]["session"]


async def test_export_membership_uses_server_computed_subtree(client, auth_headers, db_session):
    tree = await build_tree(client, auth_headers)
    ids = await resolve_export_ids(
        db_session, ExportSelection(scope="filtered",
                                    filters=QuestionFilter(subject_id=tree["math"]["id"])), 500)
    assert set(ids) == {tree["q16"]["id"], tree["q17"]["id"]}, ids


async def test_export_ignores_client_supplied_subtree_ids(client, auth_headers, db_session):
    """subject_subtree_ids 是服务端内部字段：客户端塞什么都必须被重算覆盖。"""
    tree = await build_tree(client, auth_headers)
    forged = QuestionFilter.model_validate(
        {"subject_id": tree["other"]["id"], "subject_subtree_ids": [tree["ch16"]["id"], tree["ch17"]["id"]]})
    ids = await resolve_export_ids(db_session, ExportSelection(scope="filtered", filters=forged), 500)
    assert set(ids) == {tree["qphy"]["id"]}, ids


async def test_unknown_subject_returns_empty_not_an_error(client, auth_headers):
    await build_tree(client, auth_headers)
    ids, total = await list_ids(client, 999999)
    assert ids == set() and total == 0


async def test_moving_a_chapter_changes_which_parent_finds_it(client, auth_headers):
    tree = await build_tree(client, auth_headers)
    before, _ = await list_ids(client, tree["grade8"]["id"])
    assert tree["q17"]["id"] in before

    response = await client.put(f"/api/subjects/{tree['ch17']['id']}",
                                json={"parent_id": tree["other"]["id"]}, headers=auth_headers)
    assert response.status_code == 200, response.text

    after, _ = await list_ids(client, tree["grade8"]["id"])
    assert after == {tree["q16"]["id"]}, after
    moved, _ = await list_ids(client, tree["other"]["id"])
    assert tree["q17"]["id"] in moved


async def test_subtree_ids_terminates_when_history_contains_a_cycle(db_session):
    """历史数据成环时筛选不能死循环；这是读路径，不能像写路径那样直接抛。"""
    a = Subject(name="环A", parent_id=None, sort=0)
    b = Subject(name="环B", parent_id=None, sort=0)
    db_session.add_all([a, b])
    await db_session.flush()
    a.parent_id, b.parent_id = b.id, a.id
    await db_session.commit()

    found = await subtree_ids(db_session, a.id)
    assert found == sorted([a.id, b.id]), found
