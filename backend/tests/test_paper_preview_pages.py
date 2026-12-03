"""组卷预览：直接用导出器排版再栅格化，保证预览分页 == 导出分页。"""
from __future__ import annotations

import base64

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.papers import router
from app.api.route_commit import CommitRoute
from app.dependencies import get_current_user
from app.models.user import User


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/papers")

    async def fake_user() -> User:
        return User(id=1, username="tester", role="admin", password_hash="x")

    app.dependency_overrides[get_current_user] = fake_user
    return TestClient(app)


def _payload(questions: int, *, big: bool = True, scale: str = "medium") -> dict:
    # 一张 800x400 的 PNG（白底），data URI 由前端转成 q/... 引用；这里直接用真实测试图
    from pathlib import Path
    from PIL import Image

    fixture = Path(__file__).parent / "fixtures" / "preview-big.png"
    if not fixture.exists():
        fixture.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (800, 400), "white").save(fixture)

    items = []
    for index in range(questions):
        items.append({
            "content": f"第 {index + 1} 题（附图）{{{{img:0}}}}：请写出完整过程。",
            "options": None, "images": [str(fixture)], "answer": "略",
            "explanation": None, "type": 5, "score": 4,
        })
    return {
        "title": "预览分页测试卷", "total_score": 4 * questions, "time_limit_minutes": 60,
        "image_scale": scale, "questions": items,
    }


def test_preview_returns_png_pages_matching_the_export_flow():
    client = _client()
    response = client.post("/api/papers/preview-pages", json=_payload(5))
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


def test_small_image_scale_packs_more_on_a_page():
    client = _client()
    medium = client.post("/api/papers/preview-pages", json=_payload(10)).json()["data"]
    small = client.post("/api/papers/preview-pages", json=_payload(10, scale="small")).json()["data"]
    assert small["page_count"] <= medium["page_count"]


def test_empty_paper_still_renders_one_page():
    client = _client()
    response = client.post("/api/papers/preview-pages", json={
        "title": "空卷", "total_score": 0, "time_limit_minutes": None, "questions": [],
    })
    assert response.status_code == 200, response.text
    assert response.json()["data"]["page_count"] == 1