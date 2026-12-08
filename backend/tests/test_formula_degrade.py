"""超预算公式的降级：先拆段渲染，再退回可读纯文本。"""
from __future__ import annotations

import pytest
from reportlab.lib.styles import ParagraphStyle

from app.services.exporters.field_images import pdf_field
from app.services.exporters.formula_degrade import plain_text, split_top_level
from app.services.exporters.math_layout import MathRenderer
from app.services.exporters.render_error import ExportRenderError

BS = chr(92)
STYLE = ParagraphStyle("t", fontName="Helvetica", fontSize=10.5, leading=18.5)


def test_split_keeps_operator_with_following_piece():
    source = "a+b-c"
    assert split_top_level(source) == ["a", "+b", "-c"]


def test_split_ignores_operators_inside_braces_and_brackets():
    source = BS + "left(a+b" + BS + "right)+" + BS + "frac{1}{2}"
    assert split_top_level(source) == [BS + "left(a+b" + BS + "right)", "+" + BS + "frac{1}{2}"]


def test_split_returns_single_piece_without_operators():
    assert split_top_level("x^2") == ["x^2"]


def test_plain_text_handles_fractions_and_degrees():
    assert plain_text(BS + "frac{1}{2}") == "1/2"
    assert plain_text("1" + BS + "frac{1}{2}") == "1 1/2"
    assert plain_text("57^" + BS + "circ") == "57°"


def test_plain_text_leaves_no_backslash_and_keeps_symbols():
    text = plain_text(BS + "left(a" + BS + "times b" + BS + "right)" + BS + "le 1")
    assert BS not in text
    assert "×" in text and "≤" in text


def _long_formula(count=39):
    terms = [BS + "left(+%d" % i + BS + "right)" for i in range(1, count + 1)]
    return "$" + "+".join(terms) + "$"


def test_over_budget_formula_is_split_into_pieces():
    flow = pdf_field(_long_formula(), [], "", STYLE, strict=False)
    text = "".join(getattr(item, "text", "") for item in flow)
    assert text.count("<img") >= 2, "超长公式应拆成多段渲染"
    assert BS not in text


def test_unparseable_formula_degrades_to_plain_text():
    broken = "$" + BS + "begin{pmatrix}a" + BS + BS + "b$"
    flow = pdf_field(broken, [], "", STYLE, strict=False)
    text = "".join(getattr(item, "text", "") for item in flow)
    assert BS not in text, "兜底文本里不该再出现反斜杠"


def test_parser_errors_are_normalized_to_export_error():
    renderer = MathRenderer()
    with pytest.raises(ExportRenderError) as info:
        renderer.render(BS + "begin{pmatrix}a" + BS + BS + "b", size=10.5)
    assert info.value.code == "formula_rendering"
