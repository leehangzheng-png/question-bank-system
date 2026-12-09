"""被拆成「文字 + $\\leq$ + 文字」的区间写法要合并成一条公式。"""
from __future__ import annotations

from reportlab.lib.styles import ParagraphStyle

from app.services.exporters.field_images import merge_relation_sequences, pdf_field

STYLE = ParagraphStyle("t", fontName="Helvetica", fontSize=10.5, leading=18.5)
DOLLAR = chr(36)
BACKSLASH = chr(92)


def _leq():
    return BACKSLASH + "leq"


def test_relation_sequence_is_merged_into_one_formula():
    parts = [
        ("text", "设时间为t(0"),
        ("math", _leq()),
        ("text", "t"),
        ("math", _leq()),
        ("text", "36)，当t为何值时"),
    ]
    merged = merge_relation_sequences(parts)
    assert [kind for kind, _ in merged] == ["text", "math", "text"]
    # 紧挨着的括号一起并进公式，避免「t(」留在上一行
    assert merged[1][1] == "( 0 " + _leq() + " t " + _leq() + " 36 )"
    assert merged[0][1].endswith("t")
    assert merged[2][1].startswith("，")


def test_plain_text_without_relation_is_untouched():
    parts = [("text", "图(1)与图(2)"), ("math", "x"), ("text", "后续")]
    assert merge_relation_sequences(parts) == parts


def test_pdf_field_keeps_the_range_as_one_image():
    text = ("设时间为t(0" + DOLLAR + _leq() + DOLLAR + "t" + DOLLAR + _leq() + DOLLAR
            + "36)，当t为何值时")
    flow = pdf_field(text, [], "", STYLE)
    out = "".join(getattr(item, "text", "") for item in flow)
    assert out.count("<img") == 1, "区间应只生成一张公式图片"
    assert "36" not in out.replace("<img", ""), "36 不应再作为可断行的纯文本出现"