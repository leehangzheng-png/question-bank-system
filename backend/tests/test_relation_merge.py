"""区间写法要整体不可断行：0≤t≤36 不能被拆成两行。"""
from __future__ import annotations

from reportlab.lib.styles import ParagraphStyle

from app.services.exporters.field_images import merge_relation_sequences, pdf_field

STYLE = ParagraphStyle("t", fontName="Helvetica", fontSize=10.5, leading=18.5)
DOLLAR = chr(36)
BACKSLASH = chr(92)


def _leq():
    return BACKSLASH + "leq"


def test_relation_sequence_is_merged_into_one_unbreakable_run():
    parts = [
        ("text", "设时间为t(0"),
        ("math", _leq()),
        ("text", "t"),
        ("math", _leq()),
        ("text", "36)，当t为何值时"),
    ]
    merged = merge_relation_sequences(parts)
    assert [kind for kind, _ in merged] == ["text", "nobr", "text"]
    # 括号一并纳入，符号转成 Unicode，整体作为不可断行文本
    assert merged[1][1] == "(0≤t≤36)"
    assert merged[0][1].endswith("t")
    assert merged[2][1].startswith("，")


def test_plain_text_without_relation_is_untouched():
    parts = [("text", "图(1)与图(2)"), ("math", "x"), ("text", "后续")]
    assert merge_relation_sequences(parts) == parts


def test_pdf_field_keeps_the_range_inline_with_surrounding_text():
    text = ("设时间为t(0" + DOLLAR + _leq() + DOLLAR + "t" + DOLLAR + _leq() + DOLLAR
            + "36)，当t为何值时")
    flow = pdf_field(text, [], "", STYLE)
    out = "".join(getattr(item, "text", "") for item in flow)
    assert "<nobr>(0≤t≤36)</nobr>" in out
    assert "<img" not in out, "区间应作为文本，而不是独占一行的公式图片"
    assert out.startswith("设时间为t") and "，当t为何值时" in out
