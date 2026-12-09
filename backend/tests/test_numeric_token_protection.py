"""短数值片段保护：0≤t≤36 这类写法不能在排版时被拆成两行。"""
from __future__ import annotations

from reportlab.lib.styles import ParagraphStyle

from app.services.exporters.field_images import pdf_field, protect_numeric_tokens

STYLE = ParagraphStyle("t", fontName="Helvetica", fontSize=10.5, leading=18.5)


def test_token_with_relational_operators_is_wrapped():
    wrapped = protect_numeric_tokens("设时间为t（0≤t≤36），当t为何值时")
    assert wrapped.count("$") == 2
    assert "0" in wrapped and "36" in wrapped


def test_equation_with_variables_is_wrapped():
    assert protect_numeric_tokens("若x=2是方程") == "若$x=2$是方程"


def test_chinese_units_and_plain_text_are_left_alone():
    # 只保护纯 ASCII 的数值片段；含中文的式子保持原样
    assert protect_numeric_tokens("图(1)与图(2)") == "图(1)与图(2)"
    assert protect_numeric_tokens("AB=7厘米") == "$AB=7$厘米"
    assert protect_numeric_tokens("没有公式的一句话") == "没有公式的一句话"


def test_pdf_field_renders_the_token_as_one_atomic_piece():
    flow = pdf_field("设时间为t（0≤t≤36），当t为何值时", [], "", STYLE)
    text = "".join(getattr(item, "text", "") for item in flow)
    assert text.count("<img") == 1, "整段应只生成一个公式图片"
    assert "≤" not in text, "比较符应进公式，不再以纯文本出现"
