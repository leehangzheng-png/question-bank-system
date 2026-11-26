"""Shared fixtures for the batch-import worker tests (P3 Task 3).

真实调用 `smart_doc_import` / `smart_doc_confirm`，只把最外层的文档抽取与 AI 解析
换成罐头结果——这样批次对既有写入门禁（答案、选项、图片、幂等 receipt、备份）
的依赖全部是真的。
"""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio
from docx import Document
from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.database as database_module
from app.api import imports as imports_api
from app.config import settings
from app.models.import_record import ImportRecord
from app.models.smart_doc_session import SmartDocSession
from app.models.subject import Subject
from app.models.user import User
from app.services import backup_service as backup_module
from app.services import image_service as image_module
from app.services import smart_doc_parser as parser_module
from app.services import smart_parse_service as parse_module
from app.services.document_image_budget import document_image_budget


def docx_bytes(text: str) -> bytes:
    """真实 zip 容器：让容器魔数判定与 SHA-256 都走真路径。"""
    stream = io.BytesIO()
    document = Document()
    document.add_paragraph(text)
    document.save(stream)
    return stream.getvalue()


def write_corpus(root: Path, spec: dict[str, bytes]) -> Path:
    for rel, data in spec.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def canned_preview(text: str, *, questions: list[dict] | None = None) -> dict:
    """一份文档的罐头预览：session_id 由文件名派生，保证跨调用可复现。"""
    import hashlib
    session_id = hashlib.sha256(text.encode('utf-8')).hexdigest()[:32]
    return {
        "session_id": session_id,
        "text": text * 4,
        "image_urls": [],
        "image_count": 0,
        "filename": text,
    }


def two_choice_questions() -> list[dict]:
    return [
        {"type": 1, "difficulty": 3, "content_full": "甲题？",
         "options": ["A. 1", "B. 2"], "answer": "A", "explanation": None},
        {"type": 5, "difficulty": 3, "content_full": "乙题。求值。",
         "options": None, "answer": "3", "explanation": None},
    ]


@pytest_asyncio.fixture
async def batch_env(tmp_path, monkeypatch):
    """隔离库 + 罐头抽取 + 备份打桩；返回 (maker, corpus_root, monkeypatch)。"""
    upload_root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))
    monkeypatch.setattr(image_module.image_service, "_upload_root", upload_root)
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'batch.db'}")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async def bootstrap():
        async with engine.begin() as connection:
            await connection.run_sync(database_module.Base.metadata.create_all)
        async with maker() as session:
            session.add(Subject(id=1, name="测试科目"))
            session.add(User(id=9, username="admin", password_hash="x", role="admin"))
            await session.commit()
    await bootstrap()
    monkeypatch.setattr(database_module, "async_session_factory", maker)
    monkeypatch.setattr(backup_module.backup_service, "create", _noop_backup)
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    yield maker, corpus, monkeypatch
    imports_api._smart_doc_sessions.clear()
    await engine.dispose()


async def _noop_backup(*args, **kwargs):
    return None


def owner():
    from app.models.user import User as UserModel
    return UserModel(id=9, username="admin", password_hash="x", role="admin")


def stub_extraction(monkeypatch, by_name: dict[str, list[dict]], *, stage: bool = False):
    """按上传文件名分派罐头预览与罐头解析结果。

    stage=True 时真的走 document_image_budget 建暂存目录：目录数正是
    SMART_DOC_TEMP_MAX_SESSIONS 的判据，"完成即回收"必须能在文件系统上被观察到，
    而不是在函数签名上自证。
    """
    state = {"calls": [], "previews": {}}

    def parse(path, filename=""):
        state["calls"].append(filename)
        preview = canned_preview(filename)
        state["previews"][filename] = preview
        if stage:
            with document_image_budget(preview["session_id"], 1, new_session=True) as directory:
                (directory / "img_0.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        return preview

    async def parse_text(text):
        # 上传时文件名会被清洗成 basename，而 by_name 的键是相对路径：按 basename 匹配。
        questions = []
        for name, rows in by_name.items():
            if Path(name).name in text:
                questions = rows
                break
        return {"total_count": len(questions), "questions": questions, "mode": "rule"}

    monkeypatch.setattr(parser_module.smart_doc_parser, "parse", parse)
    monkeypatch.setattr(parse_module.smart_parse_service, "parse", parse_text)
    return state