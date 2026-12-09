"""版式细节：题号顶格、答案区行距一致。"""
from __future__ import annotations

import types

import fitz

from app.services.exporters.paper_geometry import PDF_PAPER
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter


def _render(questions, include_answers: bool = False) -> fitz.Document:
    paper = types.SimpleNamespace(title="版式细节", total_score=len(questions) * 3,
                                  time_limit_minutes=30)
    data = PaperPdfExporter().export(paper, questions, include_answers=include_answers,
                                     watermark=False, username="layout").getvalue()
    return fitz.open(stream=data, filetype="pdf")


def _questions(count: int = 3):
    return [{
        "id": index + 1, "content": f"第 {index + 1} 题：下列结论正确的是（　　）",
        "options": ["1", "-2", "±1", "0"], "images": [], "answer": "A",
        "explanation": "因为 $a=b$，所以 $a+c=b+c$，$\frac{1}{2}$ 与 $\frac{3}{4}$ 同理。",
        "type": 1, "score": 3,
    } for index in range(count)]


def test_question_number_is_flush_with_the_left_margin():
    document = _render(_questions())
    try:
        page = document[0]
        xs = []
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                text = "".join(span["text"] for span in line["spans"]).strip()
                if text.startswith(("1.", "2.", "一、")):
                    xs.append(round(line["bbox"][0], 1))
        assert xs, "没找到题号行"
        assert all(abs(x - PDF_PAPER.margin_left) < 0.8 for x in xs), f"题号未顶格：{xs}"
    finally:
        document.close()


def test_answer_lines_keep_a_uniform_leading():
    document = _render(_questions(2), include_answers=True)
    try:
        page = next(p for p in document if "参考答案" in p.get_text())
        ys = []
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                if "".join(span["text"] for span in line["spans"]).strip():
                    ys.append(round(line["bbox"][1], 1))
        ys.sort()
        gaps = [round(b - a, 1) for a, b in zip(ys, ys[1:]) if 0 < b - a < 60]
        assert gaps
        leading = 18.5
        # 关心的只有"过紧"：同一段答案解析里不该出现比基准行距更小的间距
        tight = [gap for gap in gaps if gap < leading - 1.5]
        assert not tight, f"答案区存在过紧行距：{tight}"
        # 中位数应落在基准行距附近（比它大的是独立公式行/段间距，属正常）
        import statistics
        median = statistics.median(gaps)
        assert leading <= median <= leading + 4, f"行距中位数应接近 {leading}，实际 {median}（{sorted(set(gaps))}）"
    finally:
        document.close()