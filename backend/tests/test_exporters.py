"""导出器单元测试 — 覆盖 6 种格式与试卷导出。"""

import csv
import io
import json
from types import SimpleNamespace

import pytest


def _sample_rows() -> list[dict]:
    return [
        {
            "id": 1, "type": 1, "subject_name": "数学", "difficulty": 3,
            "content": "1+1=?",
            "options": ["1", "2", "3", "4"],
            "answer": "2", "explanation": "基础加法",
            "tags": ["计算"], "images": [], "image_count": 0,
        },
        {
            "id": 2, "type": 3, "subject_name": "科学", "difficulty": 1,
            "content": "地球绕太阳转。",
            "options": None, "answer": True, "explanation": None,
            "tags": [], "images": [], "image_count": 0,
        },
        {
            "id": 3, "type": 2, "subject_name": "数学", "difficulty": 5,
            "content": "选出偶数。",
            "options": ["1", "2", "3", "4"],
            "answer": ["2", "4"], "explanation": "",
            "tags": ["奇偶"], "images": [], "image_count": 0,
        },
    ]


def _sample_paper():
    paper = SimpleNamespace(
        title="期中试卷",
        total_score=15.0,
        time_limit_minutes=90,
    )
    questions = [
        {
            "qid": 1, "score": 5, "id": 1, "type": 1,
            "content": "1+1=?", "options": ["1", "2", "3", "4"],
            "answer": "2", "explanation": "基础加法", "difficulty": 3,
            "images": [], "subject_name": "数学",
            "tags": [{"id": 1, "name": "计算"}],
        },
        {
            "qid": 3, "score": 10, "id": 3, "type": 2,
            "content": "选出偶数。", "options": ["1", "2", "3", "4"],
            "answer": "2, 4", "explanation": "", "difficulty": 5,
            "images": [], "subject_name": "数学",
            "tags": [{"id": 2, "name": "奇偶"}],
        },
    ]
    return paper, questions


# ============================================================
# CSV
# ============================================================

def test_csv_export_bom_and_rows():
    from app.services.exporters.csv_exporter import CsvExporter

    data = CsvExporter().export(_sample_rows())
    text = data.decode("utf-8-sig")  # BOM 被剥离，Excel 中文兼容
    assert data.startswith(b"\xef\xbb\xbf")
    assert next(csv.reader(io.StringIO(text)))[0] == "编号"
    assert "1+1=?" in text
    # 判断题答案渲染为 正确/错误
    assert "正确" in text
    lines = [l for l in text.splitlines() if l.strip()]
    assert len(lines) == 4  # 表头 + 3 题


# ============================================================
# JSON
# ============================================================

def test_json_export_structure():
    from app.services.exporters.json_exporter import JsonExporter

    data = json.loads(JsonExporter().export(_sample_rows()).decode("utf-8"))
    assert len(data) == 3
    first = data[0]
    # type 为人类可读名，type_id 为原始数值
    assert first["type"] == "单选" and first["type_id"] == 1
    assert first["difficulty"] == "中等" and first["difficulty_id"] == 3
    assert first["subject_name"] == "数学"


# ============================================================
# Excel
# ============================================================

def test_excel_export_workbook():
    from openpyxl import load_workbook

    from app.services.exporters.excel_exporter import ExcelExporter

    data = ExcelExporter().export(_sample_rows())
    wb = load_workbook(io.BytesIO(data))
    ws = wb.active
    assert ws.cell(row=1, column=1).value == "编号"
    assert ws.cell(row=2, column=5).value == "1+1=?"
    assert ws.max_row == 4  # 表头 + 3 题


# ============================================================
# Word
# ============================================================

def test_word_export_document(tmp_path):
    from docx import Document

    from app.services.exporters.word_exporter import WordExporter

    data = WordExporter(str(tmp_path)).export(_sample_rows())
    doc = Document(io.BytesIO(data))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "1+1=?" in text
    assert "地球绕太阳转。" in text
    assert "2、4" in text  # 多选答案（顿号拼接）
    assert "基础加法" in text  # 解析


# ============================================================
# PDF
# ============================================================

def test_pdf_export_with_and_without_watermark(tmp_path):
    from app.services.exporters.pdf_exporter import PdfExporter

    rows = _sample_rows()
    with_wm = PdfExporter(str(tmp_path)).export(rows, watermark=True, username="tester")
    no_wm = PdfExporter(str(tmp_path)).export(rows, watermark=False, username="tester")

    assert with_wm.startswith(b"%PDF")
    assert no_wm.startswith(b"%PDF")
    assert len(with_wm) > 1000
    # 水印会增加少量字节（页面上叠加文字）
    assert len(with_wm) != len(no_wm)


# ============================================================
# PPT
# ============================================================

def test_ppt_export_slides_and_answers(tmp_path):
    from pptx import Presentation

    from app.services.exporters.ppt_exporter import PptExporter

    exporter = PptExporter(str(tmp_path))
    with_answers = exporter.export(_sample_rows(), include_answers=True, watermark=True, username="t")
    without_answers = exporter.export(_sample_rows(), include_answers=False)

    prs = Presentation(io.BytesIO(with_answers))
    assert len(prs.slides.__iter__.__self__._sldIdLst) == 3  # 每题一页

    # include_answers=True 时包含答案文字
    texts = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                texts.append(shape.text_frame.text)
    assert any("答案" in t for t in texts)

    prs2 = Presentation(io.BytesIO(without_answers))
    texts2 = []
    for slide in prs2.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                texts2.append(shape.text_frame.text)
    assert not any("答案" in t for t in texts2)


def test_ppt_placeholder_cleaned(tmp_path):
    from app.services.exporters.ppt_exporter import PptExporter

    assert PptExporter._clean_placeholders("看图 {{img:0}} 作答") == "看图 [图片] 作答"


# ============================================================
# 试卷导出
# ============================================================

def test_paper_pdf_export(tmp_path):
    from app.services.exporters.paper_pdf_exporter import PaperPdfExporter

    paper, questions = _sample_paper()
    buf = PaperPdfExporter().export(
        paper, questions,
        include_answers=True, watermark=True, username="tester",
    )
    data = buf.getvalue()
    assert data.startswith(b"%PDF")
    assert len(data) > 2000


@pytest.mark.parametrize("paper_export", [False, True])
@pytest.mark.parametrize("watermark", [False, True])
@pytest.mark.parametrize("has_questions", [False, True])
def test_pdf_variants_open_with_optional_watermark(
    tmp_path, paper_export, watermark, has_questions
):
    """普通/试卷 PDF 的空与非空数据均能由 PDF 阅读器打开。"""
    import fitz

    from app.services.exporters.paper_pdf_exporter import PaperPdfExporter
    from app.services.exporters.pdf_exporter import PdfExporter

    if paper_export:
        paper, questions = _sample_paper()
        data = PaperPdfExporter().export(
            paper, questions if has_questions else [], watermark=watermark,
            username="tester",
        ).getvalue()
    else:
        rows = _sample_rows() if has_questions else []
        data = PdfExporter(str(tmp_path)).export(
            rows, watermark=watermark, username="tester",
        )

    with fitz.open(stream=data, filetype="pdf") as document:
        assert document.page_count >= 1


def test_paper_pdf_survives_xml_special_chars():
    """题干含 XML 特殊字符时导出不崩溃（Paragraph 注入防护）。"""
    from app.services.exporters.paper_pdf_exporter import PaperPdfExporter

    paper, questions = _sample_paper()
    questions[0]["content"] = "若 a<b 且 b<c，则 a<c 成立吗？<测试> & 检查"
    buf = PaperPdfExporter().export(paper, questions, include_answers=False)
    assert buf.getvalue().startswith(b"%PDF")


def test_paper_word_export():
    from docx import Document

    from app.services.exporters.paper_word_exporter import PaperWordExporter

    paper, questions = _sample_paper()
    result = PaperWordExporter().export(paper, questions, include_answers=True)
    data = result.getvalue() if isinstance(result, io.BytesIO) else result
    doc = Document(io.BytesIO(data))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "期中试卷" in text
    assert "1+1=?" in text
    assert "参考答案" in text
