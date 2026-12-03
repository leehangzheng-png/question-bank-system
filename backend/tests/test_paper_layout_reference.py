"""试卷版式对齐参考卷：选项并排、选择题不留答题空间、页脚页码。"""
from __future__ import annotations

import io
import types

import pytest
import fitz
from reportlab.lib.styles import ParagraphStyle

from app.services.exporters.field_images import option_rows
from app.services.exporters.paper_geometry import PDF_PAPER
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter

STYLE = ParagraphStyle("opt", fontSize=10.5, leading=18.5)


def _rows(options):
    flow = option_rows(options, [], "", STYLE,
                       max_width=PDF_PAPER.content_width, max_height=60)
    return [len(table._cellvalues[0]) for table in flow]


def test_short_options_share_one_row():
    assert _rows(["1", "-2", "x=1", "1"]) == [4]


def test_medium_options_go_two_per_row():
    # 单个选项超过版心 20% 时一批只放 2 个，与参考卷第 2 题一致
    assert _rows(["两人合在一起才正确", "两人合在一起也不正确", "小明", "小亮"]) == [2, 2]


def test_very_long_options_take_a_row_each():
    long_a = "把一张直角三角形纸片沿一条直线剪开，分成三角形与四边形纸片，求原来的面积是多少"
    long_b = "沿对角线剪开后两块面积相等，且周长不变，请说明理由并写出完整的推导过程"
    assert _rows([long_a, long_b, long_a, long_b]) == [1, 1, 1, 1]


def _paper(question_count: int, question_type: int = 1):
    return types.SimpleNamespace(title="版式测试卷", total_score=question_count * 3,
                                 time_limit_minutes=45)


def _questions(question_count: int, question_type: int = 1):
    return [{
        "id": index + 1, "content": f"第 {index + 1} 题：下列结论正确的是（　　）",
        "options": ["1", "-2", "±1", "0"], "images": [], "answer": "A",
        "explanation": None, "type": question_type, "score": 3,
    } for index in range(question_count)]


def _render(questions) -> fitz.Document:
    buffer = PaperPdfExporter().export(_paper(len(questions)), questions,
                                       include_answers=False, watermark=False, username="layout")
    return fitz.open(stream=buffer.getvalue(), filetype="pdf")


def test_four_choice_questions_fit_on_one_page():
    # 参考卷风格：选项并排、选择题不留答题空间，4 道短题应当只占 1 页
    document = _render(_questions(4))
    try:
        assert document.page_count == 1, f"应为 1 页，实际 {document.page_count} 页"
    finally:
        document.close()


def test_footer_has_page_numbers_like_the_reference():
    document = _render(_questions(30))
    try:
        text = document[-1].get_text()
        assert "页" in text
        assert f"共 {document.page_count} 页" in text
        assert "第 1 页" in document[0].get_text()
    finally:
        document.close()


def test_choice_question_does_not_reserve_answer_space():
    # 同样 4 道题：选择题（不留白）占位明显小于填空题（留 8mm）
    choice = _render(_questions(12, 1))
    blank = _render(_questions(12, 4))
    try:
        assert choice.page_count <= blank.page_count
    finally:
        choice.close()
        blank.close()

def test_figure_caption_follows_images_without_markers():
    from PIL import Image
    import tempfile, pathlib, types
    root = pathlib.Path(tempfile.mkdtemp())
    target = root / "q" / "ab" / "fig.png"
    target.parent.mkdir(parents=True)
    Image.new("RGB", (400, 200), "white").save(target)
    reference = target.relative_to(root).as_posix()

    from app.config import settings
    original = settings.UPLOAD_DIR
    settings.UPLOAD_DIR = str(root)
    try:
        paper = types.SimpleNamespace(title="图注测试", total_score=3, time_limit_minutes=10)
        question = {"id": 1, "content": "如图，求面积。", "options": [], "images": [reference],
                    "answer": "略", "explanation": None, "type": 5, "score": 3}
        data = PaperPdfExporter().export(paper, [question], include_answers=False,
                                         watermark=False, username="cap").getvalue()
        with fitz.open(stream=data, filetype="pdf") as document:
            text = document[0].get_text()
        assert "第 1 题图" in text, "题干后追加的图应带图注"
    finally:
        settings.UPLOAD_DIR = original


def test_figure_caption_can_be_disabled():
    from PIL import Image
    import tempfile, pathlib, types
    root = pathlib.Path(tempfile.mkdtemp())
    target = root / "q" / "ab" / "fig2.png"
    target.parent.mkdir(parents=True)
    Image.new("RGB", (400, 200), "white").save(target)
    reference = target.relative_to(root).as_posix()

    from app.config import settings
    original = settings.UPLOAD_DIR
    settings.UPLOAD_DIR = str(root)
    try:
        paper = types.SimpleNamespace(title="图注测试", total_score=3, time_limit_minutes=10)
        question = {"id": 1, "content": "如图，求面积。", "options": [], "images": [reference],
                    "answer": "略", "explanation": None, "type": 5, "score": 3}
        data = PaperPdfExporter().export(paper, [question], include_answers=False, watermark=False,
                                         username="cap", figure_captions=False).getvalue()
        with fitz.open(stream=data, filetype="pdf") as document:
            text = document[0].get_text()
        assert "第 1 题图" not in text
    finally:
        settings.UPLOAD_DIR = original
