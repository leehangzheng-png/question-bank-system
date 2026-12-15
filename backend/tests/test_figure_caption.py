"""图注位置：应落在图片正下方（按图片宽度居中），而不是整行居中。"""
from __future__ import annotations

import types

import fitz
from PIL import Image as PillowImage

from app.services.exporters.paper_pdf_exporter import PaperPdfExporter


def _figure(tmp_path, width=400, height=300) -> str:
    target = tmp_path / "q" / "ab" / "figure.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    PillowImage.new("RGB", (width, height), "white").save(target)
    return target.relative_to(tmp_path).as_posix()


def test_caption_is_centred_under_the_figure(tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    reference = _figure(tmp_path)
    question = {
        "id": 1, "content": "如图，求阴影面积（　　）{{img:0}}", "options": ["1", "2", "3", "4"],
        "images": [reference], "answer": "A", "explanation": None, "type": 1, "score": 3,
    }
    paper = types.SimpleNamespace(title="图注", total_score=3, time_limit_minutes=10)
    data = PaperPdfExporter().export(paper, [question], include_answers=False,
                                     watermark=False, username="cap").getvalue()
    with fitz.open(stream=data, filetype="pdf") as document:
        page = document[0]
        captions = []
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                text = "".join(span["text"] for span in line["spans"]).strip()
                if "题图" in text:
                    captions.append(line["bbox"])
        assert captions, "应有图注"
        caption = captions[0]
        figures = [rect for image in page.get_images(full=True)
                   for rect in page.get_image_rects(image[0]) if rect.width > 40]
        assert figures, "应有图片"
        figure = max(figures, key=lambda rect: rect.width * rect.height)
    caption_center = (caption[0] + caption[2]) / 2
    figure_center = (figure.x0 + figure.x1) / 2
    assert abs(caption_center - figure_center) < 6, (
        f"图注应居中于图片下方：图注中心 {caption_center:.1f}，图片中心 {figure_center:.1f}")
    assert caption[1] >= figure.y1 - 1, "图注应在图片下方"
