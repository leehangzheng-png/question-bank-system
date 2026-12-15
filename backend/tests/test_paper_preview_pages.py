"""组卷预览：直接用导出器排版再栅格化，保证预览分页 == 导出分页。"""
from __future__ import annotations

import base64

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.papers import router
from app.api.route_commit import CommitRoute
from app.config import settings
from app.dependencies import get_current_user
from app.models.user import User


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/papers")

    async def fake_user() -> User:
        return User(id=1, username="tester", role="admin", password_hash="x")

    app.dependency_overrides[get_current_user] = fake_user
    return TestClient(app)


def _payload(questions: int, root, *, scale: str = "medium") -> dict:
    """造一份带 800x400 附图的预览请求。

    图片引用必须是上传根目录下的相对引用（q/xx/yy.png），不能是绝对路径：
    existing_image_path 只认 q/ 开头的引用，绝对路径在严格导出下会报
    「图片不可用」。
    """
    from PIL import Image

    target = root / "q" / "ab" / "preview-big.png"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (800, 400), "white").save(target)
    reference = target.relative_to(root).as_posix()

    items = []
    for index in range(questions):
        items.append({
            "content": f"第 {index + 1} 题（附图）{{{{img:0}}}}：请写出完整过程。",
            "options": None, "images": [reference], "answer": "略",
            "explanation": None, "type": 5, "score": 4,
        })
    return {
        "title": "预览分页测试卷", "total_score": 4 * questions, "time_limit_minutes": 60,
        "image_scale": scale, "questions": items,
    }


def test_preview_returns_png_pages_matching_the_export_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    client = _client()
    response = client.post("/api/papers/preview-pages", json=_payload(5, tmp_path))
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["page_count"] >= 1, "至少要有一页"
    assert len(data["pages"]) == data["page_count"]
    for encoded in data["pages"]:
        raw = base64.b64decode(encoded)
        assert raw.startswith(b"\x89PNG"), "每页都应是 PNG"
    # A4 @1.2 倍缩放
    assert data["width"] == pytest.approx(595.3 * 1.2, abs=1)
    assert data["height"] == pytest.approx(841.9 * 1.2, abs=1)


def test_small_image_scale_packs_more_on_a_page(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    client = _client()
    medium = client.post("/api/papers/preview-pages", json=_payload(10, tmp_path)).json()["data"]
    small = client.post("/api/papers/preview-pages", json=_payload(10, tmp_path, scale="small")).json()["data"]
    assert small["page_count"] <= medium["page_count"]


def test_preview_degrades_broken_formula_instead_of_failing(tmp_path, monkeypatch):
    """预览走宽松模式：坏公式退回可读文本、照样出页；正式导出仍报 422。"""
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    client = _client()
    payload = {
        "title": "坏公式预览", "total_score": 4, "time_limit_minutes": None,
        "questions": [{"content": "计算 $" + chr(92) + "unknown{x}$ 的值", "options": None,
                       "images": None, "answer": "略", "explanation": None, "type": 5, "score": 4}],
    }
    response = client.post("/api/papers/preview-pages", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["page_count"] >= 1


def test_empty_paper_still_renders_one_page():
    client = _client()
    response = client.post("/api/papers/preview-pages", json={
        "title": "空卷", "total_score": 0, "time_limit_minutes": None, "questions": [],
    })
    assert response.status_code == 200, response.text
    assert response.json()["data"]["page_count"] == 1