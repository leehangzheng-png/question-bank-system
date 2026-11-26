import json
from pathlib import Path
"""端到端冒烟测试 — 独立临时数据库上运行完整应用，覆盖核心用户流程。

原为手动冒烟脚本（35 项），沉淀为自动化测试以确保 CI 可持续验证。

覆盖：登录、五题型创建与答案归一化、筛选、搜索、语义搜索、
xlsx/pptx 导出、练习全流程（含防作弊与错题本）、分享全流程（密码保护）、
备份（管理员）、删除题目、统计字段。
"""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from starlette.middleware import Middleware
from app.middleware.maintenance import MaintenanceModeMiddleware
import app.main as main_module
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.api.images as images_api
import app.api.questions as questions_api
import app.api.semantic_search as semantic_api
import app.database as app_database
import app.services.backup_service as backup_service_mod
import app.services.image_service as image_service_mod
import app.services.import_service as import_service_mod
from app.config import settings
from app.database import Base, install_sqlite_foreign_keys
from app.main import app
from app.models.user import User
from app.models.export_task_admission import ExportTaskAdmission
from app.repositories.export_task_repo import ExportTaskRepository
from app.services.export_tasks.contracts import ExportTaskLimits
from app.services.export_tasks.files import ExportTaskFiles
from app.services.export_tasks.runtime import ExportProcessRuntime
from app.services.export_tasks.scheduler import ExportTaskScheduler
from app.services.export_tasks.service import ExportTaskService
from app.services.maintenance_service import MaintenanceCoordinator
from app.services.auth_service import hash_password
from app.services.sqlite_restore import resolve_alembic_head


@pytest_asyncio.fixture
async def e2e(tmp_path, monkeypatch):
    """独立文件数据库 + 完整应用（含 lifespan 之外的初始化）。

    patch 点：
    - app.database / import_service / backup_service 的 engine 与 session 工厂
    - settings 的 SQLITE_PATH / UPLOAD_DIR / BACKUP_DIR（隔离到 tmp_path）
    - ImageService 单例（缓存了 upload_root，需重建并替换各处绑定）
    """
    # Each fixture runs on a fresh event loop. Real asyncio synchronization
    # primitives must not be inherited from the previous complete-app fixture.
    coordinator = MaintenanceCoordinator()
    middleware = [
        Middleware(item.cls, *item.args, **{**item.kwargs, 'coordinator': coordinator})
        if item.cls is MaintenanceModeMiddleware else item
        for item in app.user_middleware
    ]
    monkeypatch.setattr(app, 'user_middleware', middleware)
    monkeypatch.setattr(app, 'middleware_stack', None)
    monkeypatch.setattr(backup_service_mod, 'maintenance_coordinator', coordinator)
    monkeypatch.setattr(main_module, 'maintenance_coordinator', coordinator)

    db_file = tmp_path / "e2e.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    install_sqlite_foreign_keys(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        revision = resolve_alembic_head(
            Path(__file__).resolve().parents[1] / "alembic.ini",
            f"sqlite+aiosqlite:///{db_file}",
        )
        await conn.execute(
            text("CREATE TABLE alembic_version(version_num TEXT NOT NULL)")
        )
        await conn.execute(
            text("INSERT INTO alembic_version VALUES (:revision)"),
            {"revision": revision},
        )
    maker = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    # 种子管理员
    async with maker() as s:
        s.add(ExportTaskAdmission(id=1))
        s.add(User(username="admin", password_hash=hash_password("admin123456"), role="admin"))
        await s.commit()

    monkeypatch.setattr(app_database, "async_session_factory", maker)
    monkeypatch.setattr(semantic_api, "async_session_factory", maker)
    monkeypatch.setattr(app_database, "engine", engine)
    monkeypatch.setattr(import_service_mod, "async_session_factory", maker)
    monkeypatch.setattr(backup_service_mod, "async_session_factory", maker)
    monkeypatch.setattr(backup_service_mod, "engine", engine)
    monkeypatch.setattr(settings, "SQLITE_PATH", str(db_file))
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "BACKUP_DIR", str(tmp_path / "backups"))

    new_image_service = image_service_mod.ImageService()
    monkeypatch.setattr(image_service_mod, "image_service", new_image_service)
    monkeypatch.setattr(images_api, "image_service", new_image_service)
    monkeypatch.setattr(questions_api.assets, "image_service", new_image_service)

    limits = ExportTaskLimits.from_settings(settings)
    files = ExportTaskFiles(tmp_path / 'export_tasks', limits)
    runtime = ExportProcessRuntime(files.root, limits)
    repository = ExportTaskRepository(maker, limits)
    scheduler = ExportTaskScheduler(repository, files, runtime, coordinator, limits)
    service = ExportTaskService(repository, maker, files, coordinator, limits)
    monkeypatch.setattr(app.state, 'export_scheduler', scheduler, raising=False)
    monkeypatch.setattr(app.state, 'export_task_service', service, raising=False)
    await scheduler.start()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://e2e",
                              follow_redirects=True, timeout=60) as client:
            yield client
    finally:
        await scheduler.shutdown()
        await engine.dispose()


@pytest.mark.asyncio
async def test_e2e_full_user_journey(e2e: AsyncClient):
    ok = 0

    def check(name: str, cond: bool, detail: str = ""):
        nonlocal ok
        assert cond, f"{name} 失败 {detail}"
        ok += 1

    # ---- 健康检查 / 登录 / 权限 ----
    r = await e2e.get("/api/health")
    check("健康检查", r.status_code == 200 and r.json()["data"]["database"] == "ok")

    r = await e2e.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123456"})
    check("登录", r.status_code == 200 and r.json()["code"] == 0)
    H = {"Authorization": f"Bearer {r.json()['data']['token']['access_token']}"}

    r = await e2e.post("/api/v1/subjects/", json={"name": "X"})
    check("未登录写操作被拒", r.status_code == 401)

    # ---- 科目 ----
    r = await e2e.post("/api/v1/subjects/", json={"name": "冒烟数学"}, headers=H)
    check("创建科目", r.status_code == 200)
    subject_id = r.json()["data"]["id"]
    r = await e2e.get("/api/v1/subjects/tree")
    check("科目树含新科目", any(n["name"] == "冒烟数学" for n in r.json()["data"]))

    # ---- 五种题型创建 + 归一化 ----
    payloads = [
        {"type": 1, "content": "1+1=?", "options": ["1", "2", "3", "4"], "answer": "B"},
        {"type": 2, "content": "以下哪些是偶数?", "options": ["1", "2", "3", "4"], "answer": "B,D"},
        {"type": 3, "content": "地球绕太阳转", "answer": "对"},
        {"type": 4, "content": "中国的首都是____", "answer": "北京"},
        {"type": 5, "content": "简述勾股定理", "answer": "a^2+b^2=c^2"},
    ]
    qids = []
    for p in payloads:
        r = await e2e.post("/api/v1/questions/", json={"subject_id": subject_id, "difficulty": 2, **p}, headers=H)
        check(f"创建题型{p['type']}", r.status_code == 200, r.text[:150])
        qids.append(r.json()["data"]["id"])

    r = await e2e.get(f"/api/v1/questions/{qids[2]}", headers=H)
    check("判断题归一化为 true", r.json()["data"]["answer"] is True)
    r = await e2e.get(f"/api/v1/questions/{qids[1]}", headers=H)
    check("多选归一化为数组", r.json()["data"]["answer"] == ["B", "D"])

    # ---- 筛选与搜索 ----
    r = await e2e.get("/api/v1/questions/", params={"difficulty": "1,2"})
    check("难度多值筛选", r.json()["data"]["total"] == 5)
    r = await e2e.get("/api/v1/questions/", params={"keyword": "勾股"})
    check("关键词搜索", r.json()["data"]["total"] == 1)
    r = await e2e.post("/api/v1/semantic-search/", json={"query": "勾股定理相关题目", "top_k": 5}, headers=H)
    check("语义搜索不崩溃", r.status_code == 200)

    # ---- 导出 ----
    r = await e2e.post("/api/v1/exports/preview-count", json={}, headers=H)
    check("导出数量预览", r.json()["data"]["count"] == 5)
    r = await e2e.post("/api/v1/exports/", json={"format": "xlsx", "watermark": True}, headers=H)
    check("xlsx 导出", r.status_code == 200 and len(r.content) > 500)
    r = await e2e.post("/api/v1/exports/", json={"format": "pptx", "watermark": False}, headers=H)
    check("pptx 导出（关水印不崩溃）", r.status_code == 200 and len(r.content) > 1000)

    # ---- 练习全流程 ----
    r = await e2e.post("/api/v1/practice/start", json={"mode": "sequential", "filters": {"count": 5}}, headers=H)
    check("练习开始且不下发答案", "answer" not in (r.json()["data"]["current_question"] or {}))
    session_id = r.json()["data"]["session"]["id"]
    answered = 0
    while True:
        r = await e2e.get(f"/api/v1/practice/session/{session_id}/next", headers=H)
        data = r.json()["data"]
        if data.get("completed"):
            break
        q = data["current_question"]
        wrong_answer = False if q["type"] == 3 else "ZZZ"
        r2 = await e2e.post(
            f"/api/v1/practice/session/{session_id}/answer",
            json={"question_id": q["id"], "answer": wrong_answer, "time_spent_ms": 123},
            headers=H,
        )
        check(f"提交答案(题{q['id']})", r2.status_code == 200, r2.text[:120])
        answered += 1
        assert answered <= 6
    r = await e2e.get("/api/v1/practice/stats", headers=H)
    check("练习统计", r.json()["data"]["total_answers"] == answered)
    r = await e2e.post(f"/api/v1/wrong-book/{qids[0]}", headers=H)
    check("手动加入错题本", r.status_code == 200, r.text[:120])
    r = await e2e.get("/api/v1/wrong-book", headers=H)
    wb = r.json()["data"]
    check("错题本有记录且含答案", wb["total"] == 1 and "answer" in wb["items"][0])

    # ---- 分享全流程 ----
    r = await e2e.post(f"/api/v1/share/{qids[0]}", json={"password": "pw1", "expire_hours": 24}, headers=H)
    check("创建分享", r.status_code == 200)
    share_token = r.json()["data"]["token"]
    r = await e2e.get(f"/api/v1/share/{share_token}")
    view = r.json()["data"]
    check("未验证密码不下发内容", view["need_password"] is True and view["content"] == "")
    r = await e2e.post(f"/api/v1/share/{share_token}/verify", json={"password": "pw1"})
    check("密码验证后返回内容", r.json()["data"]["content"] == "1+1=?")
    r = await e2e.get("/api/v1/share/", headers=H)
    check("我的分享列表", r.json()["data"]["total"] >= 1)
    r = await e2e.delete(f"/api/v1/share/{share_token}", headers=H)
    check("删除分享", r.status_code == 200)

    # ---- 备份（管理员）----
    r = await e2e.post("/api/v1/backups/", json={"note": "冒烟"}, headers=H)
    check("创建备份", r.status_code == 200, r.text[:150])
    backup = r.json()["data"]
    check(
        "备份响应标识完整包且不含路径",
        backup["filename"].endswith(".qbbackup")
        and "/" not in backup["filename"]
        and backup["backup_format"] == "package_v1"
        and backup["includes_assets"] is True,
    )
    r = await e2e.get("/api/v1/backups/", headers=H)
    check("备份列表", any(b["id"] == backup["id"] for b in r.json()["data"]))

    # ---- 引用保护：已答题拒绝删除，未答题删除同步试卷及练习 ----
    r = await e2e.post('/api/v1/questions/', json={
        'subject_id': subject_id, 'type': 3, 'difficulty': 2,
        'content': '未答题删除与引用保护验证', 'answer': False,
    }, headers=H)
    check('创建未答测试题', r.status_code == 200, r.text[:150])
    pending_qid = r.json()['data']['id']
    r = await e2e.post('/api/v1/practice/start', json={
        'mode': 'sequential', 'filters': {'subject_id': subject_id, 'count': 6},
    }, headers=H)
    check('建立未答题单', r.status_code == 200, r.text[:150])
    pending_session_id = r.json()['data']['session']['id']
    check('未答题单初始题数', r.json()['data']['session']['total_questions'] == 6)
    r = await e2e.post("/api/v1/papers/", json={
        "title": "冒烟试卷",
        "question_ids_order": [{"qid": qids[0], "score": 5}, {"qid": pending_qid, "score": 5}],
    }, headers=H)
    check("创建试卷", r.status_code == 200, r.text[:150])
    paper_id = r.json()["data"]["id"]

    r = await e2e.delete(f"/api/v1/questions/{qids[0]}", headers=H)
    check('已答题拒绝删除', r.status_code == 409, r.text[:150])
    r = await e2e.get(f'/api/v1/questions/{qids[0]}', headers=H)
    check('被保护的已答题仍可读取', r.status_code == 200)
    r = await e2e.post('/api/v1/questions/batch-delete',
        json={'ids': [qids[0], pending_qid]}, headers=H)
    check('混合批删整批拒绝', r.status_code == 409, r.text[:150])
    r = await e2e.get(f'/api/v1/questions/{pending_qid}', headers=H)
    check('被拒批次中的未答题也保留', r.status_code == 200)
    r = await e2e.get(f'/api/v1/papers/{paper_id}', headers=H)
    detail = r.json()['data']
    check('拒绝删除保留试卷引用与分数',
          [q['qid'] for q in detail['questions']] == [qids[0], pending_qid]
          and detail['total_score'] == 10)

    r = await e2e.delete(f'/api/v1/questions/{pending_qid}', headers=H)
    check('删除未答题目', r.status_code == 200, r.text[:150])
    r = await e2e.get(f"/api/v1/papers/{paper_id}", headers=H)
    detail = r.json()["data"]
    check("试卷引用同步清理", [q['qid'] for q in detail['questions']] == [qids[0]])
    check("试卷总分同步重算", detail["total_score"] == 5)
    r = await e2e.get(f'/api/v1/practice/session/{pending_session_id}/next', headers=H)
    data = r.json()['data']
    check('未答删除题被跳过且会话继续', r.status_code == 200 and data['completed'] is False
          and data['session']['total_questions'] == 5 and data['session']['skipped_count'] == 1
          and data['session']['answered_count'] == 0)
    r = await e2e.get('/api/v1/practice/stats', headers=H)
    check('删除不损失既有作答统计', r.json()['data']['total_answers'] == answered)
    r = await e2e.get(f'/api/v1/practice/session/{session_id}', headers=H)
    check('既有完成会话历史保留', r.status_code == 200 and r.json()['data']['answered_count'] == answered
          and r.json()['data']['is_completed'] is True)

    # ---- 统计 ----
    r = await e2e.get("/api/v1/stats/full")
    sd = r.json()["data"]
    check("统计含 last_import_time/percentage/label",
          "last_import_time" in sd["overview"] and "percentage" in sd["by_type"][0]
          and "label" in sd["by_difficulty"][0])


@pytest.mark.asyncio
async def test_e2e_file_import_roundtrip(e2e: AsyncClient):
    """文件导入全流程：CSV 上传预览 → multipart 确认 → 二次导入去重。"""
    r = await e2e.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123456"})
    H = {"Authorization": f"Bearer {r.json()['data']['token']['access_token']}"}

    r = await e2e.post("/api/v1/subjects/", json={"name": "导入科目"}, headers=H)
    subject_id = r.json()["data"]["id"]

    csv_content = (
        "题型,题目内容,选项,答案,解析,难度\n"
        "单选题,3+3=?,6|7|8|9,6,加法,1\n"
        "判断题,水往低处流,,对,,2\n"
    )
    files = {"file": ("questions.csv", csv_content.encode("utf-8"), "text/csv")}

    # 预览（需认证）
    r = await e2e.post("/api/v1/imports/preview", files=files, params={"format": "csv"}, headers=H)
    assert r.status_code == 200, r.text
    preview = r.json()["data"]
    assert preview["total_count"] == 2
    tokens = [item["token"] for item in preview["items"]]
    assert all(not item["is_duplicate"] for item in preview["items"])

    # 确认导入（multipart：文件 + selected_tokens）
    files = {"file": ("questions.csv", csv_content.encode("utf-8"), "text/csv")}
    r = await e2e.post(
        "/api/v1/imports/confirm",
        files=files,
        data={"selected_tokens": json.dumps(tokens), "subject_id": str(subject_id),
              "tag_ids": "[]", "format": "csv",
              "source_fingerprint": preview["source_fingerprint"]},
        headers=H,
    )
    assert r.status_code == 200, r.text
    result = r.json()["data"]
    assert result["success"] == 2

    # 数据库中可检索到
    r = await e2e.get("/api/v1/questions/", params={"keyword": "3+3"})
    assert r.json()["data"]["total"] == 1

    # 二次导入：重复被跳过
    files = {"file": ("questions.csv", csv_content.encode("utf-8"), "text/csv")}
    r = await e2e.post("/api/v1/imports/preview", files=files, params={"format": "csv"}, headers=H)
    preview2 = r.json()["data"]
    assert preview2["duplicate_count"] == 2

    files = {"file": ("questions.csv", csv_content.encode("utf-8"), "text/csv")}
    r = await e2e.post(
        "/api/v1/imports/confirm",
        files=files,
        data={"selected_tokens": json.dumps(tokens), "subject_id": str(subject_id),
              "tag_ids": "[]", "format": "csv",
              "source_fingerprint": preview2["source_fingerprint"]},
        headers=H,
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["duplicates_skipped"] == 2
    assert r.json()["data"]["success"] == 0
