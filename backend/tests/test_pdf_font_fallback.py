"""主字体缺字时的回退渲染：•、≥ 等符号不能再画成方框。"""
from __future__ import annotations

import types

import fitz
import pytest

from app.services.exporters.chinese_font import register_chinese_font
from app.services.exporters.font_fallback import FALLBACK_FONT_NAME, ensure_fallback_font, escape_with_fallback
from app.services.exporters.symbol_normalize import normalize_export_text
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter


@pytest.fixture(scope="module")
def cjk_font() -> str:
    return register_chinese_font()


def _char_missing_from(font_name: str) -> str | None:
    """找一个主字体确实没有的字符（不同系统的 CJK 字体覆盖范围不同）。"""
    from reportlab.pdfbase import pdfmetrics
    face = pdfmetrics.getFont(font_name).face
    for candidate in ("\ufffd", "\u2022", "\u224c", "\u2460", "\u2300", "\u263a", "\U00020000"):
        if ord(candidate) not in face.charToGlyph:
            return candidate
    return None


def test_symbol_missing_from_primary_font_is_wrapped(cjk_font):
    # 主字体缺字时必须回退到备用字体而不是画方框；
    # 具体用哪个字符取决于环境（SimHei / Noto CJK 覆盖范围不同），所以动态挑一个。
    if ensure_fallback_font() is None:
        pytest.skip("this environment has no fallback font available")
    missing = _char_missing_from(cjk_font)
    if missing is None:
        pytest.skip("primary font covers every probe character")
    markup = escape_with_fallback(f"④ S△ABD{missing}S△CDG", cjk_font)
    assert f'<font name="{FALLBACK_FONT_NAME}">{missing}</font>' in markup
    assert "S△ABD" in markup


def test_symbol_present_in_primary_font_is_left_alone(cjk_font):
    markup = escape_with_fallback("△ABC≌△DEF ∠A", cjk_font)
    assert "<font" not in markup
    assert "△ABC≌△DEF" in markup


def test_builtin_font_without_cmap_does_not_crash():
    # 归一化先于字体检查：• 会变成 ·，内置字体没有 cmap 也不该抛异常
    assert escape_with_fallback("A•B", "Helvetica") == "A·B"


def test_export_strips_zero_width_characters(cjk_font):
    # 零宽字符会把 $…$ 拆断，KaTeX 解析失败后公式会退化成原文
    assert normalize_export_text("EG\u200b/BC") == "EG/BC"
    assert normalize_export_text("\ufeffA\u200d") == "A"
    # 填空用的方块本身有意义，不能被清掉
    assert normalize_export_text("5□(-1)") == "5□(-1)"


def test_export_normalizes_the_bullet_to_a_middle_dot(cjk_font):
    # 库里的原文不动，导出时把 U+2022 换成 U+00B7（数学排版习惯的中间点）
    assert normalize_export_text("S△ABD•S△CDG") == "S△ABD·S△CDG"
    assert normalize_export_text("") == ""
    assert normalize_export_text("没有可疑符号") == "没有可疑符号"


def test_exported_pdf_keeps_the_bullet_glyph(cjk_font):
    paper = types.SimpleNamespace(title="符号回退", total_score=3, time_limit_minutes=10)
    question = {
        "id": 1, "content": "④ S△ABD•S△CDG＝S△BDG•S△ACD", "options": [], "images": [],
        "answer": "A", "explanation": None, "type": 5, "score": 3,
    }
    data = PaperPdfExporter().export(paper, [question], include_answers=False,
                                     watermark=False, username="glyph").getvalue()
    with fitz.open(stream=data, filetype="pdf") as document:
        text = document[0].get_text()
    assert "·" in text, "导出后应是中间点，不能变成方框或丢失"
    assert "•" not in text, "导出不该再出现项目符号写法"