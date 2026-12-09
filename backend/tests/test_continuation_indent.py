"""被图片切开的续写段落要保持悬挂缩进（不能回到版心左边界）。"""
from __future__ import annotations

from PIL import Image as PillowImage
from reportlab.lib.styles import ParagraphStyle

from app.services.exporters.field_images import pdf_field

BACKSLASH = chr(92)


def _figure(tmp_path):
    target = tmp_path / "q" / "ab" / "fig.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    # 用大图：小图会被行内化，不会把段落切开
    PillowImage.new("RGB", (900, 900), "white").save(target)
    return target.relative_to(tmp_path).as_posix()


def _paragraphs(flow):
    found = []
    for item in flow:
        if type(item).__name__ == "Paragraph":
            found.append(item)
        elif type(item).__name__ == "KeepTogether":
            found.extend(_paragraphs(getattr(item, "_content", [])))
    return found


def test_continuation_paragraph_keeps_the_hanging_indent(tmp_path):
    style = ParagraphStyle("stem", fontName="Helvetica", fontSize=10.5, leading=18.5,
                           leftIndent=21, firstLineIndent=-21)
    reference = _figure(tmp_path)
    flow = pdf_field("图前文字{{img:0}}图后文字（5分）", [reference], str(tmp_path), style,
                     max_width=489, max_height=120, max_inline_height=15)
    paragraphs = _paragraphs(flow)
    assert len(paragraphs) >= 2, "图片应把段落切成至少两段"
    first, second = paragraphs[0], paragraphs[-1]
    assert first.style.firstLineIndent == -21
    assert second.style.leftIndent == 21
    assert second.style.firstLineIndent == 0, "续写段第一行不能回到版心左边界"


def test_symbol_map_keys_are_real_latex_commands():
    from app.services.exporters.field_images import _SYMBOL_TEXT

    assert _SYMBOL_TEXT[BACKSLASH + "leq"] == "≤"
    assert _SYMBOL_TEXT[BACKSLASH + "times"] == "×"
    assert _SYMBOL_TEXT[BACKSLASH + "neq"] == "≠"