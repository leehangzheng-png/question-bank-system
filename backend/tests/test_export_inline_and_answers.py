"""导出侧的三处加固：答案解码、行内小图、坏公式不炸。"""
from __future__ import annotations

import types

import fitz
import pytest
from PIL import Image as PillowImage
from reportlab.lib.styles import ParagraphStyle

from app.services.exporters.field_images import pdf_field
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter
from app.services.exporters.symbol_normalize import clean_answer_text

STYLE = ParagraphStyle("t", fontName="Helvetica", fontSize=10.5, leading=18.5)
BACKSLASH = chr(92)


def test_clean_answer_text_decodes_json_literal():
    import json

    assert clean_answer_text('"A"') == "A"
    # 用 json.dumps 造真实数据形态，避免手写转义出错
    fraction = "$" + BACKSLASH + "frac{1}{2}$，答案"
    assert clean_answer_text(json.dumps(fraction)) == fraction
    assert clean_answer_text('"A' + BACKSLASH + 'uFF0CB"') == "A，B"
    assert clean_answer_text("正常答案") == "正常答案"
    assert clean_answer_text(None) == ""
    # 只是"看起来像引号"但不是 JSON：原样返回，不能乱改
    assert clean_answer_text('"A、B') == '"A、B'


def _fraction_image(tmp_path):
    target = tmp_path / "q" / "ab" / "half.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    PillowImage.new("RGB", (13, 35), "white").save(target)
    return target.relative_to(tmp_path).as_posix()


def _figures(flow):
    from reportlab.platypus import Image

    found = []
    for item in flow:
        if isinstance(item, Image):
            found.append(item)
        elif type(item).__name__ == "KeepTogether":
            found.extend(_figures(getattr(item, "_content", [])))
    return found


def test_small_image_inside_a_sentence_stays_inline(tmp_path):
    reference = _fraction_image(tmp_path)
    flow = pdf_field("所以等于{{img:0}}倍", [reference], str(tmp_path), STYLE,
                     max_width=500, max_height=400)
    # 行内：不产生独立的 Image flowable，图片在段落里
    assert _figures(flow) == []
    assert any("<img" in getattr(item, "text", "") for item in flow)


def test_standalone_image_still_becomes_its_own_block(tmp_path):
    reference = _fraction_image(tmp_path)
    flow = pdf_field("{{img:0}}", [reference], str(tmp_path), STYLE,
                     max_width=500, max_height=400)
    assert len(_figures(flow)) == 1


def test_broken_formula_degrades_instead_of_failing():
    broken = "$57^" + BACKSLASH + BACKSLASH + "circ$"
    flow = pdf_field(broken, [], "", STYLE, strict=False)
    text = " ".join(getattr(item, "text", "") for item in flow)
    assert "57" in text


def test_broken_formula_still_raises_in_strict_mode():
    from app.services.exporters.render_error import ExportRenderError

    broken = "$57^" + BACKSLASH + BACKSLASH + "circ$"
    with pytest.raises(ExportRenderError):
        pdf_field(broken, [], "", STYLE, strict=True)


def test_answer_section_has_no_wrapping_quotes():
    paper = types.SimpleNamespace(title="答案格式", total_score=3, time_limit_minutes=10)
    question = {
        "id": 1, "content": "题干（　　）", "options": [], "images": [],
        "answer": '"A"', "explanation": "解析", "type": 5, "score": 3,
    }
    data = PaperPdfExporter().export(paper, [question], include_answers=True,
                                     watermark=False, username="ans").getvalue()
    with fitz.open(stream=data, filetype="pdf") as document:
        text = "".join(page.get_text() for page in document)
    assert "1. A" in text.replace("\n", " ")
    assert '"A"' not in text
