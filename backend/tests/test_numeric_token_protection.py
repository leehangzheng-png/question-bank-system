"""短数值片段保护：0≤t≤36 这类写法不能在排版时被拆成两行。"""
from __future__ import annotations

from reportlab.lib.styles import ParagraphStyle

from app.services.exporters.field_images import pdf_field

STYLE = ParagraphStyle("t", fontName="Helvetica", fontSize=10.5, leading=18.5)


def _render(text: str) -> str:
    flow = pdf_field(text, [], "", STYLE)
    return "".join(getattr(item, "text", "") for item in flow)


def test_token_with_relational_operators_is_unbreakable():
    out = _render("设时间为t（0≤t≤36），当t为何值时")
    assert "<nobr>（0≤t≤36）</nobr>" in out, out
    assert "<img" not in out, "不应变成独占一行的图片"


def test_equation_with_variables_is_unbreakable():
    out = _render("若x=2是方程")
    assert "<nobr>x=2</nobr>" in out, out


def test_chinese_units_and_plain_text_are_left_alone():
    assert "<nobr>" not in _render("图(1)与图(2)")
    assert "<nobr>" not in _render("没有公式的一句话")


def test_tokens_inside_existing_math_are_not_touched():
    text = "求和 $\\sum_{i=1}^{2}i$ 的结果"
    assert "<nobr>" not in _render(text)
