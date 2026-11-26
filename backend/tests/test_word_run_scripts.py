"""Word's baseline is part of mathematical content, including inherited styles."""
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_UNDERLINE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import pytest

from app.exceptions import BadRequestError
from app.services.smart_doc_parser import SmartDocParser
from app.services.exporters.math_layout import MathRenderer
from app.services.exporters.math_segments import math_segments


def extract(doc, tmp_path):
    path = tmp_path / 'scripts.docx'
    doc.save(path)
    return SmartDocParser()._parse_docx(path)


def test_superscript_and_subscript_do_not_become_ordinary_digits(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. y=ax')
    p.add_run('2').font.superscript = True
    p.add_run('，点P'); p.add_run('12').font.subscript = True
    p.add_run('。')
    result = extract(doc, tmp_path)
    assert result[0] == r'1. y=a\({x}^{2}\)，点\({P}_{12}\)。'
    assert result.metadata['run_script_formula_count'] == 2
    assert result.metadata['formula_count'] == 2
    renderer = MathRenderer()
    assert renderer.render('{x}^{2}').png and renderer.render('{P}_{12}').png


def test_character_style_inherits_script_and_direct_baseline_cancels_it(tmp_path):
    doc = Document()
    parent = doc.styles.add_style('Raised', WD_STYLE_TYPE.CHARACTER)
    parent.font.superscript = True
    child = doc.styles.add_style('RaisedChild', WD_STYLE_TYPE.CHARACTER)
    child.base_style = parent
    p = doc.add_paragraph('1. x')
    p.add_run('n', style=child)
    normal = p.add_run('2', style=child)
    node = OxmlElement('w:vertAlign'); node.set(qn('w:val'), 'baseline')
    normal._r.get_or_add_rPr().append(node)
    assert extract(doc, tmp_path)[0] == r'1. \({x}^{n}\)2'


def test_paragraph_style_script_is_preserved(tmp_path):
    doc = Document()
    style = doc.styles.add_style('Lowered', WD_STYLE_TYPE.PARAGRAPH)
    style.font.subscript = True
    doc.add_paragraph('12', style)
    assert extract(doc, tmp_path)[0] == r'\({}_{12}\)'


@pytest.mark.parametrize('length', [10, 15])
def test_standalone_underlined_blanks_survive_fill_in_import(tmp_path, length):
    doc = Document()
    p = doc.add_paragraph('7．如图，系数的值是')
    p.add_run(' ' * length).underline = True
    p.add_run('．')
    text, _ = extract(doc, tmp_path)
    assert text == '7．如图，系数的值是' + '_' * length + '．'


def test_blank_inherits_underline_and_respects_direct_override(tmp_path):
    doc = Document()
    base = doc.styles.add_style('BlankBase', WD_STYLE_TYPE.CHARACTER)
    base.font.underline = True
    child = doc.styles.add_style('BlankChild', WD_STYLE_TYPE.CHARACTER)
    child.base_style = base
    p = doc.add_paragraph('1. A')
    p.add_run('    ', style=child)
    p.add_run('B')
    p.add_run('    ', style=child).underline = False
    p.add_run('C')
    p.add_run('    ', style=child).underline = WD_UNDERLINE.WORDS
    p.add_run('D')
    p.add_run('existing text', style=child)
    assert extract(doc, tmp_path)[0] == '1. A____B    C    Dexisting text'


def test_paragraph_underline_keeps_trailing_blank_and_excludes_hidden_spaces(tmp_path):
    doc = Document()
    style = doc.styles.add_style('FillIn', WD_STYLE_TYPE.PARAGRAPH)
    style.font.underline = True
    p = doc.add_paragraph('填入', style)
    p.add_run('    ').font.hidden = True
    p.add_run('值')
    p.add_run('\u00a0\u00a0\u3000')
    assert extract(doc, tmp_path)[0] == '填入    值___'


@pytest.mark.parametrize('opening,closing', [('$', '$'), ('$$', '$$'), (r'\(', r'\)'), (r'\[', r'\]')])
def test_visible_fill_line_cannot_change_literal_math_in_adjacent_runs(tmp_path, opening, closing):
    doc = Document()
    p = doc.add_paragraph('1. ' + opening + 'x')
    p.add_run('   ').underline = True
    p.add_run('+1' + closing + ' 等于')
    p.add_run('    ').underline = True
    assert extract(doc, tmp_path)[0] == '1. ' + opening + 'x   +1' + closing + ' 等于____'


def test_display_math_split_across_word_paragraphs_preserves_blank_style_as_spaces(tmp_path):
    doc = Document()
    doc.add_paragraph('1. $$x')
    p = doc.add_paragraph('+')
    p.add_run('\u00a0\u3000').underline = True
    p.add_run('1')
    doc.add_paragraph('$$')
    assert extract(doc, tmp_path)[0] == '1. $$x\n+\u00a0\u30001\n$$'


@pytest.mark.parametrize('literal', ['$10', '$$未闭合', r'\(未闭合', r'\[未闭合', r'\$10'])
def test_unmatched_delimiter_in_previous_question_cannot_hide_answer_line(tmp_path, literal):
    doc = Document()
    doc.add_paragraph('1. 一个账户有 ' + literal + '。')
    p = doc.add_paragraph('2. 圆的半径是')
    p.add_run('   ').underline = True
    p.add_run('。')
    assert extract(doc, tmp_path)[0] == '1. 一个账户有 ' + literal + '。\n2. 圆的半径是___。'


def test_currency_and_later_formula_keep_independent_answer_lines(tmp_path):
    doc = Document()
    doc.add_paragraph('1. 价格 $10。')
    p = doc.add_paragraph('2. $x')
    p.add_run('   ').underline = True
    p.add_run('+1$ 等于')
    p.add_run('   ').underline = True
    assert extract(doc, tmp_path)[0] == '1. 价格 $10。\n2. $x   +1$ 等于___'


def test_unresolved_legacy_symbol_cannot_silently_disappear(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. 角')
    node = OxmlElement('w:sym')
    node.set(qn('w:font'), 'Wingdings'); node.set(qn('w:char'), 'F061')
    p.add_run()._r.append(node)
    with pytest.raises(BadRequestError, match='符号'):
        extract(doc, tmp_path)


def test_script_outside_supported_text_is_not_flattened(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. x')
    p.add_run('{unsafe}').font.superscript = True
    with pytest.raises(BadRequestError, match='上下标'):
        extract(doc, tmp_path)


def test_adjacent_script_runs_and_formula_have_unambiguous_delimiters(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. x')
    p.add_run('1').font.superscript = True
    p.add_run('2').font.superscript = True
    p.add_run('$y$')
    text = extract(doc, tmp_path)[0]
    assert [(kind, value) for kind, value in math_segments(text) if kind != 'text'] == [
        ('math', '{x}^{12}'), ('math', 'y')]


def test_native_triangle_subscript_uses_verified_symbol_mapping(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. S')
    p.add_run('△ABC').font.subscript = True
    assert extract(doc, tmp_path)[0] == r'1. \({S}_{\triangle ABC}\)'
    assert MathRenderer().render(r'{S}_{\triangle ABC}').png


def test_math_artwork_contains_the_base_so_script_baseline_is_retained(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. y=ax')
    p.add_run('2').font.superscript = True
    p.add_run('，点P'); p.add_run('1').font.subscript = True
    text = extract(doc, tmp_path)[0]
    assert [value for kind, value in math_segments(text) if kind != 'text'] == ['{x}^{2}', '{P}_{1}']


@pytest.mark.parametrize('positions', [('superscript','subscript'), ('subscript','superscript'),
    ('superscript','subscript','superscript'), ('subscript','superscript','subscript')])
def test_interleaved_scripts_cannot_reorder_or_invent_a_stacked_formula(tmp_path, positions):
    doc = Document(); p = doc.add_paragraph('1. x')
    for index, position in enumerate(positions, 1):
        setattr(p.add_run(str(index)).font, position, True)
    with pytest.raises(BadRequestError, match='交错'):
        extract(doc, tmp_path)


def test_superscript_vertical_bar_renders_as_math(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. x')
    p.add_run('|').font.superscript = True
    assert extract(doc, tmp_path)[0] == r'1. \({x}^{|}\)'


def test_superscript_small_hyphen_minus_renders_as_math(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. x')
    p.add_run('|﹣5').font.superscript = True
    assert extract(doc, tmp_path)[0] == r'1. \({x}^{|-5}\)'


def test_cjk_subscript_degrades_to_literal_text(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. 四边形')
    p.add_run('矩形').font.subscript = True
    result = extract(doc, tmp_path)
    assert result[0] == '1. 四边形矩形'
    assert result.metadata['run_script_degraded_count'] == 1
    assert result.metadata['run_script_formula_count'] == 0
    # 文案必须覆盖全部被降级的字符类别，不能只说"中文"
    assert result.metadata['warnings'] == [
        'Word上下标中的非数学文字（中文、全角标点与符号）已按原文降级为普通文字（1 处），请人工核对排版语义。']


def test_cjk_degrade_keeps_every_character(tmp_path):
    doc = Document(); p = doc.add_paragraph('2. ')
    p.add_run('正比例函数').font.subscript = True
    p.add_run('与').font.superscript = True
    assert extract(doc, tmp_path)[0] == '2. 正比例函数与'


def test_unmapped_currency_sign_degrades_to_literal_text(tmp_path):
    doc = Document(); p = doc.add_paragraph('3. x')
    p.add_run('€').font.superscript = True
    result = extract(doc, tmp_path)
    assert result[0] == '3. x€'
    assert result.metadata['run_script_degraded_count'] == 1
    assert result.metadata['run_script_formula_count'] == 0


def test_control_character_in_script_is_still_rejected(tmp_path):
    from app.services.word_run_scripts import WordRunScripts
    doc = Document(); p = doc.add_paragraph('3. x')
    run = p.add_run('y'); run.font.superscript = True
    with pytest.raises(BadRequestError, match='上下标文字'):
        WordRunScripts(doc).render(run._r, '\x07')


def test_overlong_script_is_still_rejected(tmp_path):
    doc = Document(); p = doc.add_paragraph('4. x')
    p.add_run('a' * 257).font.superscript = True
    with pytest.raises(BadRequestError, match='上下标文字'):
        extract(doc, tmp_path)


def test_superscript_prime_and_en_dash_render_as_math(tmp_path):
    doc = Document(); p = doc.add_paragraph('1. x')
    p.add_run('′2').font.superscript = True
    assert extract(doc, tmp_path)[0] == r'1. \({x}^{\prime 2}\)'


def test_superscript_fullwidth_minus_renders_as_math(tmp_path):
    doc = Document(); p = doc.add_paragraph('2. x')
    p.add_run('|5－n|').font.superscript = True
    assert extract(doc, tmp_path)[0] == r'2. \({x}^{|5-n|}\)'


def test_latin_label_with_primes_stays_math(tmp_path):
    doc = Document(); p = doc.add_paragraph('3. x')
    p.add_run('BC′B′').font.subscript = True
    # 撇号沿用 SYMBOLS 的写法约定：命令后带一个空格（KaTeX 忽略它）
    assert extract(doc, tmp_path)[0] == r'3. \({x}_{BC\prime B\prime }\)'


def test_mixed_cjk_label_degrades_keeping_every_character(tmp_path):
    doc = Document(); p = doc.add_paragraph('4. ')
    p.add_run('梯形ACC′B′').font.subscript = True
    result = extract(doc, tmp_path)
    assert result[0] == '4. 梯形ACC′B′'
    assert result.metadata['run_script_degraded_count'] == 1


def test_parallelogram_and_fullwidth_comma_degrade_to_literal_text(tmp_path):
    doc = Document(); p = doc.add_paragraph('5. ')
    p.add_run('▱').font.subscript = True
    p.add_run('，').font.subscript = True
    result = extract(doc, tmp_path)
    assert result[0] == '5. ▱，'
    assert result.metadata['run_script_degraded_count'] == 2


def test_ascii_punctuation_in_script_stays_math(tmp_path):
    doc = Document(); p = doc.add_paragraph('6. x')
    p.add_run('2?').font.superscript = True
    assert extract(doc, tmp_path)[0] == r'6. \({x}^{2?}\)'


def test_fullwidth_digits_and_curly_quotes_degrade(tmp_path):
    doc = Document(); p = doc.add_paragraph('7. ')
    for text in ('．', '□', '‘'):
        p.add_run(text).font.superscript = True
    result = extract(doc, tmp_path)
    assert result[0] == '7. ．□‘'
    assert result.metadata['run_script_degraded_count'] == 3
