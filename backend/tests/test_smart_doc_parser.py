"""文档智能解析回归测试 — PDF 图片占位符按阅读顺序交错。

背景: 修复前 _parse_pdf 先把整页所有图片的 {{img:N}} 占位符塞到文本最前，
导致 AI 无法把图片归属到具体题目。这里锁定「占位符必须落在其所属题目文字之后」。
"""

from __future__ import annotations

import io

import fitz
import pytest
from PIL import Image

from app.exceptions import BadRequestError
from app.services.smart_doc_parser import SmartDocParser


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (20, 20), (0, 0, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _build_pdf(path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "QUESTION_ONE", fontsize=12)
    page.insert_image(fitz.Rect(72, 100, 120, 148), stream=_make_png_bytes())
    page.insert_text((72, 170), "QUESTION_TWO", fontsize=12)
    page.insert_image(fitz.Rect(72, 200, 120, 248), stream=_make_png_bytes())
    page.insert_text((72, 270), "QUESTION_THREE", fontsize=12)
    doc.save(str(path))
    doc.close()


def test_parse_pdf_interleaves_images_with_text(tmp_path):
    pdf_path = tmp_path / "sample.pdf"
    _build_pdf(pdf_path)

    text, images = SmartDocParser()._parse_pdf(pdf_path)

    assert len(images) == 2
    i0 = text.index("{{img:0}}")
    i1 = text.index("{{img:1}}")
    q1 = text.index("QUESTION_ONE")
    q2 = text.index("QUESTION_TWO")
    q3 = text.index("QUESTION_THREE")
    # 每张图必须落在其所属题目文字之后、下一题之前
    assert q1 < i0 < q2 < i1 < q3


@pytest.mark.parametrize('explicit_limit',[24,None])
def test_pdf_with_25_images_honors_explicit_limit_and_current_default(tmp_path,explicit_limit):
    path = tmp_path / "many.pdf"
    pdf = fitz.open()
    image = _make_png_bytes()
    for index in range(25):
        page = pdf.new_page()
        page.insert_text((72, 72), f"QUESTION_{index}", fontsize=12)
        page.insert_image(fitz.Rect(72, 100, 120, 148), stream=image)
    pdf.save(str(path))
    pdf.close()

    parser=SmartDocParser(max_images=explicit_limit)
    if explicit_limit is not None:
        with pytest.raises(BadRequestError, match="图片.*上限"):
            parser._parse_pdf(path)
    else:
        _,images=parser._parse_pdf(path)
        assert len(images)==25
