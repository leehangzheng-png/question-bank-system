"""`w:sym` 旧式字体符号：语料实测 12 个码位（484 次）必须映射为 Unicode 字符。

取证：工作日志/2026-11-10-P2根因核查/wsym_pairs.txt 与 wsym_context.txt。
未命中的字体或码位继续拒绝，并把字体名与码位写进原因，便于整改原件。
"""
import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.exceptions import BadRequestError
from app.services.smart_doc_parser import SmartDocParser
from app.services.word_symbol_fonts import symbol_to_text

# (w:font, w:char) -> 期望字符；上下文取自语料原句
OBSERVED = [
    ('Symbol', 'F0A2', '′'),      # 四边形A′B′C′D′
    ('Symbol', 'F0D0', '∠'),      # ∠AOB、∠1
    ('Symbol', 'F03D', '='),      # AC=a
    ('Symbol', 'F02B', '+'),      # 3+(-2)=1
    ('Symbol', 'F02D', '−'),      # B(−a, a−3)
    ('Symbol Tiger', 'F032', '²'),  # AP²=AC²+PC²
    ('Symbol', 'F061', 'α'),      # ∠α
    ('Symbol', 'F05E', '⊥'),      # CA⊥AB
    ('Symbol', 'F0B0', '°'),      # 50°
    ('Symbol', 'F02C', '，'),      # 90°，即 DG⊥BC
    ('Symbol', 'F0B3', '≤'),      # n ≤ 1
]


def extract(doc, tmp_path):
    path = tmp_path / 'sym.docx'
    doc.save(path)
    return SmartDocParser()._parse_docx(path)


def add_symbol(paragraph, font, char):
    node = OxmlElement('w:sym')
    node.set(qn('w:font'), font)
    node.set(qn('w:char'), char)
    paragraph.add_run()._r.append(node)


@pytest.mark.parametrize('font,char,expected', OBSERVED)
def test_all_observed_codes_map_to_their_unicode_glyph(font, char, expected):
    assert symbol_to_text(font, char) == expected


@pytest.mark.parametrize('font,char,expected', OBSERVED)
def test_mapped_output_is_unicode_not_a_latex_command(font, char, expected):
    value = symbol_to_text(font, char)
    assert value == expected
    assert '\\' not in value and '$' not in value


def test_symbol_tiger_variant_is_accepted():
    assert symbol_to_text('Symbol Tiger', 'F032') == '²'


def test_unknown_code_rejected_with_font_and_code():
    with pytest.raises(BadRequestError, match='Symbol.*F0FF'):
        symbol_to_text('Symbol', 'F0FF')


def test_wingdings_font_rejected_with_font_name():
    with pytest.raises(BadRequestError, match='Wingdings'):
        symbol_to_text('Wingdings', 'F0A2')


def test_lowercase_char_code_is_accepted():
    assert symbol_to_text('symbol', 'f0a2') == '′'


def test_symbol_runs_reach_the_extracted_text(tmp_path):
    doc = Document()
    p = doc.add_paragraph('1. 如图，')
    add_symbol(p, 'Symbol', 'F0D0')
    p.add_run('AOB＝50')
    add_symbol(p, 'Symbol', 'F0B0')
    p.add_run('，则∠的补角是')
    result = extract(doc, tmp_path)
    assert '∠AOB＝50°' in result[0]
    assert 'F0' not in result[0]
