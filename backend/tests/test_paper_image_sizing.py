"""试卷图片尺寸：PDF 与 Word 共用同一套版心比例（L1 + L5）。"""
from __future__ import annotations

import io

import pytest
from docx import Document
from docx.shared import Pt
from reportlab.lib.styles import getSampleStyleSheet
from PIL import Image as PillowImage

from app.services.exporters.field_images import pdf_field, word_field
from app.services.exporters.paper_geometry import (
    PDF_PAPER, WORD_PAPER, fit_image_size, image_box, mm_to_pt,
)


def test_page_geometry_matches_exporter_margins():
    # 按参考卷：PDF 左右 15mm、上下 18mm；Word 左右 20mm、上下 18mm
    assert PDF_PAPER.margin_left == pytest.approx(mm_to_pt(15))
    assert PDF_PAPER.margin_top == pytest.approx(mm_to_pt(18))
    assert PDF_PAPER.margin_bottom == pytest.approx(mm_to_pt(18))
    assert WORD_PAPER.margin_left == pytest.approx(mm_to_pt(20))
    assert PDF_PAPER.content_width > WORD_PAPER.content_width
    assert PDF_PAPER.content_height == pytest.approx(WORD_PAPER.content_height)


@pytest.mark.parametrize("scale,ratio_w,ratio_h", [
    ("small", 0.55, 0.07), ("medium", 0.80, 0.13), ("large", 0.90, 0.18),
])
def test_question_image_ratios(scale, ratio_w, ratio_h):
    for geometry in (PDF_PAPER, WORD_PAPER):
        width, height = image_box(geometry, "question", scale)
        assert width == pytest.approx(geometry.content_width * ratio_w)
        assert height == pytest.approx(geometry.content_height * ratio_h)


@pytest.mark.parametrize("ratio_w,ratio_h", [(0.45, 0.09)])
def test_option_image_ratios(ratio_w, ratio_h):
    for geometry in (PDF_PAPER, WORD_PAPER):
        width, height = image_box(geometry, "option", "medium")
        assert width == pytest.approx(geometry.content_width * ratio_w)
        assert height == pytest.approx(geometry.content_height * ratio_h)


def test_image_box_rejects_unknown_role():
    with pytest.raises(ValueError):
        image_box(PDF_PAPER, "caption")


def test_default_question_height_matches_the_reference_exam():
    # 中档 13% 版心高（实测临界点：14% 会多出一页）-> 739.8 * 0.13 ≈ 96pt（约 34mm）
    _, height = image_box(PDF_PAPER, "question")
    assert height == pytest.approx(PDF_PAPER.content_height * 0.13, abs=0.3)
    assert 88 < height < 108


def test_fit_never_enlarges_a_small_image():
    assert fit_image_size(120, 80, 408, 146) == (120, 80)


def test_fit_caps_by_height_and_keeps_aspect_ratio():
    width, height = fit_image_size(1600, 1200, 408, 146)
    assert height == pytest.approx(146)
    assert width == pytest.approx(146 * 1600 / 1200)


def test_fit_caps_by_width_and_keeps_aspect_ratio():
    width, height = fit_image_size(3000, 400, 408, 146)
    assert width == pytest.approx(408)
    assert height == pytest.approx(408 * 400 / 3000)


def test_fit_rejects_non_positive_input():
    with pytest.raises(ValueError):
        fit_image_size(0, 10, 408, 146)
    with pytest.raises(ValueError):
        fit_image_size(10, 10, 0, 146)


def _pictures(flow):
    """Collect Image flowables, including the ones wrapped in KeepTogether."""
    found = []
    for item in flow:
        if item.__class__.__name__ == "Image":
            found.append(item)
        elif item.__class__.__name__ == "KeepTogether":
            found.extend(_pictures(item._content))
    return found


def _write_image(root, size, name="pic.png"):
    """Write an image under the upload root and return its q/... reference."""
    target = root / "q" / "ab" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    PillowImage.new("RGB", size, "white").save(target)
    return target.relative_to(root).as_posix()


def test_pdf_field_respects_the_paper_box(tmp_path):
    reference = _write_image(tmp_path, (1600, 1200))
    style = getSampleStyleSheet()["Normal"]
    box = image_box(PDF_PAPER, "question")
    flow = pdf_field("题干 {{img:0}}", [reference], str(tmp_path), style,
                     max_width=box[0], max_height=box[1])
    pictures = _pictures(flow)
    assert pictures, "图片没有被插入"
    picture = pictures[0]
    # reportlab 把绘制尺寸放在 drawWidth/drawHeight（imageWidth 是原始像素）
    assert picture.drawWidth <= box[0] + 0.01
    assert picture.drawHeight <= box[1] + 0.01
    assert picture.drawHeight == pytest.approx(box[1], abs=0.5)
    assert picture.drawWidth / picture.drawHeight == pytest.approx(1600 / 1200, rel=1e-3)


def test_word_field_respects_the_paper_box(tmp_path):
    reference = _write_image(tmp_path, (3000, 400))
    doc = Document()
    box = image_box(WORD_PAPER, "question")
    word_field(doc, "题干 {{img:0}}", [reference], str(tmp_path),
               max_width=box[0], max_height=box[1])
    shapes = doc.inline_shapes
    assert len(shapes) == 1
    assert shapes[0].width <= Pt(box[0]) + Pt(0.01)
    assert shapes[0].height <= Pt(box[1]) + Pt(0.01)
    assert shapes[0].width == pytest.approx(Pt(box[0]), abs=1)


@pytest.mark.parametrize("scale", ["small", "medium", "large"])
def test_every_scale_stays_inside_the_text_column(scale):
    for geometry in (PDF_PAPER, WORD_PAPER):
        width, height = image_box(geometry, "question", scale)
        assert 0 < width <= geometry.content_width
        assert 0 < height <= geometry.content_height * 0.30


def test_scales_are_ordered_small_medium_large():
    small = image_box(PDF_PAPER, "question", "small")
    medium = image_box(PDF_PAPER, "question", "medium")
    large = image_box(PDF_PAPER, "question", "large")
    assert small[1] < medium[1] < large[1]
    assert small[0] < medium[0] < large[0]
    # 选项图三档都要比同档题目图小
    for scale in ("small", "medium", "large"):
        assert image_box(PDF_PAPER, "option", scale)[1] < image_box(PDF_PAPER, "question", scale)[1]


def test_default_scale_is_medium():
    assert image_box(PDF_PAPER) == image_box(PDF_PAPER, "question", "medium")


def test_unknown_scale_is_rejected():
    with pytest.raises(ValueError):
        image_box(PDF_PAPER, "question", "huge")


def test_export_request_accepts_only_known_scales():
    from pydantic import ValidationError
    from app.schemas.paper_schema import PaperExportRequest

    assert PaperExportRequest(format="pdf").image_scale == "medium"
    assert PaperExportRequest(format="pdf", image_scale="small").image_scale == "small"
    with pytest.raises(ValidationError):
        PaperExportRequest(format="pdf", image_scale="gigantic")