"""题目与图片对齐测试 — 覆盖多图段落、图文顺序、表格位置、悬空占位符防护。"""

import io
import time
from pathlib import Path

from PIL import Image as PILImage
import pytest


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    """生成指定颜色的 1x1 PNG（用于区分不同图片）。"""
    buf = io.BytesIO()
    PILImage.new("RGB", (8, 8), color).save(buf, format="PNG")
    return buf.getvalue()


RED = _png_bytes((255, 0, 0))
GREEN = _png_bytes((0, 200, 0))
assert RED != GREEN


# ============================================================
# 文件导入 WordParser：多图段落不再重复返回第一张
# ============================================================

def test_word_parser_multi_image_paragraph(tmp_path):
    from docx import Document
    from docx.shared import Inches

    from app.services.parsers.word_parser import WordParser

    doc = Document()
    para = doc.add_paragraph("[单选] [1]")
    doc.add_paragraph("下图所示的两个图形分别是什么？")
    p = doc.add_paragraph()
    p.add_run().add_picture(io.BytesIO(RED), width=Inches(1))
    p.add_run().add_picture(io.BytesIO(GREEN), width=Inches(1))
    doc.add_paragraph("A. 圆和方 B. 方和圆")
    doc.add_paragraph("答案：A")
    doc.add_paragraph("---")
    doc.add_paragraph("第二题")

    file_path = tmp_path / "multi.docx"
    doc.save(str(file_path))

    questions = WordParser().parse(file_path)
    first = questions[0]
    assert len(first.images) == 2
    # 两张图片字节必须不同（此前 bug：重复返回第一张）
    assert first.images[0] != first.images[1]
    assert set(first.images) == {RED, GREEN}


# ============================================================
# 文档导入 SmartDocParser：图文顺序与表格位置
# ============================================================

def _build_doc(tmp_path: Path) -> Path:
    from docx import Document
    from docx.shared import Inches

    doc = Document()
    doc.add_paragraph("题一：1+1=?")
    p = doc.add_paragraph()
    run = p.add_run("看图：")
    run.add_picture(io.BytesIO(RED), width=Inches(1))
    doc.add_paragraph("题二：2+2=?")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "表格甲"
    table.rows[0].cells[1].text = "表格乙"
    doc.add_paragraph("题三：3+3=?")

    file_path = tmp_path / "order.docx"
    doc.save(str(file_path))
    return file_path


def test_smart_doc_image_placeholder_at_real_position(tmp_path):
    """占位符出现在其真实文档位置（图片所在 run 处），而非段落文字之前。"""
    from app.services.smart_doc_parser import smart_doc_parser

    text, images = smart_doc_parser._parse_docx(_build_doc(tmp_path))
    assert len(images) == 1

    lines = [l for l in text.splitlines() if l.strip()]
    # 同段落的run不应被人为拆成多行，图片紧随其所在run文字。
    assert lines[0] == "题一：1+1=?"
    assert lines[1] == "看图：{{img:0}}"
    assert lines[2] == "题二：2+2=?"
    # 图片占位符必须在"题一"之后、"题二"之前
    pos_img = text.index("{{img:0}}")
    assert text.index("题一") < pos_img < text.index("题二")


def test_smart_doc_table_keeps_document_order(tmp_path):
    """表格按文档位置插入，不再整体挪到文末打乱题序。"""
    from app.services.smart_doc_parser import smart_doc_parser

    text, _ = smart_doc_parser._parse_docx(_build_doc(tmp_path))
    pos_q2 = text.index("题二")
    pos_table = text.index("表格甲")
    pos_q3 = text.index("题三")
    assert pos_q2 < pos_table < pos_q3


def test_smart_doc_table_images_keep_placeholder(tmp_path):
    """表格选项中的图片必须进入文档索引，而不是被 cell.text 吞掉。"""
    from docx import Document
    from docx.shared import Inches

    from app.services.smart_doc_parser import smart_doc_parser

    doc = Document()
    doc.add_paragraph("题目：请选择正确图形")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "A."
    table.cell(0, 1).paragraphs[0].add_run().add_picture(
        io.BytesIO(GREEN), width=Inches(1)
    )
    file_path = tmp_path / "table-image.docx"
    doc.save(str(file_path))

    text, images = smart_doc_parser._parse_docx(file_path)
    assert images == [GREEN]
    assert "{{img:0}}" in text


def test_smart_doc_rejects_25_images_instead_of_silent_truncation(tmp_path, monkeypatch):
    """超过预算时整份文档显式拒绝，不返回看似完整的前 20 张。"""
    from docx import Document
    from docx.shared import Inches

    from app.config import settings
    from app.exceptions import BadRequestError
    from app.services.smart_doc_parser import SmartDocParser

    parser = SmartDocParser(max_images=20)   # 用例钉的是“超限就整份拒绝”这条规则，
    limit = parser.MAX_IMAGES                # 不是生产默认值；随默认值膨胀会让夹具凭空变慢

    doc = Document()
    for i in range(limit + 5):
        p = doc.add_paragraph()
        p.add_run().add_picture(io.BytesIO(_png_bytes((i % 255, 10, 10))), width=Inches(1))

    file_path = tmp_path / "many.docx"
    doc.save(str(file_path))

    upload_root = tmp_path / "uploads"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))
    with pytest.raises(BadRequestError, match="图片.*上限"):
        parser.parse(file_path)
    assert not upload_root.exists()

    # 提高显式预算后，全部 25 张按原次序保留。
    text, images = SmartDocParser(max_images=limit + 5)._parse_docx(file_path)
    assert len(images) == limit + 5
    import re
    refs = re.findall(r"\{\{img:(\d+)\}\}", text)
    assert refs == [str(index) for index in range(limit + 5)]


def test_smart_doc_confirm_localizes_document_image_indices():
    """确认入库前，图片引用必须改为每题 images 数组的局部索引。"""
    from app.api.imports import _localize_question_image_references

    content, options, explanation, answer, indices = _localize_question_image_references({
        "content_full": "题干先看 {{img:3}}，再看 {{img:1}}，重复 {{img:3}}",
        "options": ["A. {{img:1}}", "B. {{img:7}}"],
    })

    assert indices == [3, 1, 7]
    assert content == "题干先看 {{img:0}}，再看 {{img:1}}，重复 {{img:0}}"
    assert options == ["A. {{img:1}}", "B. {{img:2}}"]
    assert explanation is None


@pytest.mark.asyncio
async def test_discard_smart_doc_session_removes_temp_images(tmp_path, monkeypatch):
    """取消、确认失败或 TTL 过期必须同时清理内存会话和临时图片目录。"""
    from app.api import imports as imports_api
    from app.config import settings

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    session_id = "discard-me"
    temp_dir = tmp_path / "smart_doc" / session_id
    temp_dir.mkdir(parents=True)
    (temp_dir / "img_0.png").write_bytes(RED)
    imports_api._smart_doc_sessions[session_id] = {"created_at": 0}

    await imports_api._discard_doc_session(session_id)

    assert session_id not in imports_api._smart_doc_sessions
    assert not temp_dir.exists()


@pytest.mark.asyncio
async def test_smart_doc_confirm_persists_local_images_and_cleans_session(tmp_path, monkeypatch):
    """确认导入必须真实落盘到题目目录，并清理未引用图片与临时会话。"""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.api import imports as imports_api
    from app.api.imports import SmartDocConfirmRequest, smart_doc_confirm
    from app.config import settings
    from app.database import Base
    from app.models.question import Question
    from app.models.subject import Subject
    from app.models.user import User
    from app.services import backup_service as backup_service_module
    from app.services import image_service as image_service_module

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(image_service_module.image_service, "_upload_root", settings.upload_dir_path)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'smart-doc.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as db:
        db.add(Subject(id=1, name="测试科目", sort=0))
        await db.commit()

    async def no_backup(*_args, **_kwargs):
        return None

    import app.database as database_module
    monkeypatch.setattr(database_module, "async_session_factory", factory)
    monkeypatch.setattr(backup_service_module.backup_service, "create", no_backup)

    session_id = "confirm-images"
    temp_dir = settings.upload_dir_path / "smart_doc" / session_id
    temp_dir.mkdir(parents=True)
    (temp_dir / "img_0.png").write_bytes(RED)
    (temp_dir / "img_1.png").write_bytes(GREEN)
    imports_api._smart_doc_sessions[session_id] = {
        "user_id": 9,
        "created_at": time.time(),
        "image_urls": [],
        "questions": [{
            "type": 1,
            "difficulty": 3,
            "content_full": "题干 {{img:1}}，选项见图",
            "options": ["A. {{img:1}}", "B. 文字"],
            "answer": "A",
            "explanation": "",
        }],
    }

    result = await smart_doc_confirm(
        SmartDocConfirmRequest(session_id=session_id, selected_indices=[1]),
        User(id=9, username="owner", password_hash="x", role="user"),
    )

    assert result.data.success == 1
    async with factory() as db:
        question = (await db.execute(select(Question))).scalar_one()
    assert question.content == "题干 {{img:0}}，选项见图"
    assert question.options == ["A. {{img:0}}", "B. 文字"]
    assert len(question.images) == 1
    assert question.images[0].startswith(f"q/{question.id}/")
    assert (settings.upload_dir_path / question.images[0]).read_bytes() == GREEN
    assert not (settings.upload_dir_path / "q" / "0").exists()
    assert not temp_dir.exists()
    assert session_id not in imports_api._smart_doc_sessions

    await engine.dispose()
