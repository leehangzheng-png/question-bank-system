"""编号样式引用须经过实际 DOCX 提取与切题，不丢失可见题号。"""
import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

from app.exceptions import BadRequestError
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number


def _style(doc, style_id, num_id=None, base=None, kind='numbering'):
    properties = (f'<w:pPr><w:numPr><w:numId w:val="{num_id}"/></w:numPr></w:pPr>'
                  if num_id is not None else '')
    inheritance = f'<w:basedOn w:val="{base}"/>' if base else ''
    doc.styles.element.append(parse_xml(
        f'<w:style {nsdecls("w")} w:type="{kind}" w:styleId="{style_id}">'
        f'<w:name w:val="{style_id}"/>{inheritance}{properties}</w:style>'))


def _linked(doc, num_id=43, style_id='QuestionNumbering', override=''):
    root = doc.part.numbering_part.element
    root.append(parse_xml(f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{num_id}">'
                          f'<w:numStyleLink w:val="{style_id}"/></w:abstractNum>'))
    root.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="{num_id}">'
                          f'<w:abstractNumId w:val="{num_id}"/>{override}</w:num>'))


def test_linked_numbering_reaches_question_splitter(tmp_path):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'QuestionNumbering', 42)
    _linked(doc)
    for content in ('计算一加一。', '计算二加二。'):
        _number(doc.add_paragraph(content), num_id=43)
    text = _extract(doc, tmp_path)
    assert text.splitlines() == ['1. 计算一加一。', '2. 计算二加二。']
    assert len(_heuristic_parse(text)) == 2


def test_linked_multilevel_options_restart_after_each_question(tmp_path):
    doc = Document()
    _definition(doc, _level() + _level(1, 'upperLetter', '%2.'))
    _style(doc, 'QuestionNumbering', 42)
    _linked(doc)
    for content in ('请选择一个值。', '请选择另一个值。'):
        _number(doc.add_paragraph(content), num_id=43)
        for option in ('一', '二', '三', '四'):
            _number(doc.add_paragraph(option), num_id=43, level=1)
    questions = _heuristic_parse(_extract(doc, tmp_path))
    assert len(questions) == 2
    assert [q.options for q in questions] == [['A. 一', 'B. 二', 'C. 三', 'D. 四']] * 2


def test_linked_instance_override_and_counters_remain_independent(tmp_path):
    doc = Document()
    _definition(doc, _level(), start_override=4)
    _style(doc, 'QuestionNumbering', 42)
    _linked(doc, override='<w:lvlOverride w:ilvl="0"><w:startOverride w:val="7"/></w:lvlOverride>')
    _linked(doc, num_id=44)
    for num_id in (42, 43, 44, 42, 43, 44):
        _number(doc.add_paragraph('正文'), num_id=num_id)
    assert _extract(doc, tmp_path).splitlines() == [
        '4. 正文', '7. 正文', '4. 正文', '5. 正文', '8. 正文', '5. 正文']


def test_nested_links_with_numbering_style_based_on_ignored(tmp_path):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'BaseNumbering', 999)
    _style(doc, 'QuestionNumbering', 42, base='BaseNumbering')
    _linked(doc)
    _style(doc, 'OuterNumbering', 43)
    _linked(doc, num_id=44, style_id='OuterNumbering')
    _number(doc.add_paragraph('正文'), num_id=44)
    assert _extract(doc, tmp_path) == '1. 正文'


def test_linked_full_level_override_replaces_inherited_start_and_format(tmp_path):
    doc = Document()
    _definition(doc, _level(), start_override=4)
    _style(doc, 'QuestionNumbering', 42)
    _linked(doc, override=f'<w:lvlOverride w:ilvl="0">{_level(fmt="lowerRoman", text="%1)")}</w:lvlOverride>')
    for _ in range(2):
        _number(doc.add_paragraph('正文'), num_id=43)
    assert _extract(doc, tmp_path).splitlines() == ['i) 正文', 'ii) 正文']


def test_empty_instance_override_does_not_erase_inherited_start(tmp_path):
    doc = Document()
    _definition(doc, _level(), start_override=4)
    _style(doc, 'QuestionNumbering', 42)
    _linked(doc, override='<w:lvlOverride w:ilvl="0"/>')
    _number(doc.add_paragraph('正文'), num_id=43)
    assert _extract(doc, tmp_path) == '4. 正文'


@pytest.mark.parametrize('kind', ['missing_style', 'wrong_style_type', 'missing_num_id',
                                  'missing_parent', 'disabled_numbering', 'missing_num'])
def test_broken_numbering_style_link_is_rejected_explicitly(tmp_path, kind):
    doc = Document()
    _definition(doc, _level())
    if kind != 'missing_style':
        _style(doc, 'QuestionNumbering',
               {'wrong_style_type': 42, 'disabled_numbering': 0, 'missing_num': 999}.get(kind),
               base='Absent' if kind == 'missing_parent' else None,
               kind='paragraph' if kind == 'wrong_style_type' else 'numbering')
    _linked(doc)
    _number(doc.add_paragraph('正文'), num_id=43)
    with pytest.raises(BadRequestError, match='缺失|类型|无有效'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('kind', ['self_num', 'mutual_num'])
def test_cycles_in_numbering_styles_stop_with_a_clear_error(tmp_path, kind):
    doc = Document()
    _style(doc, 'QuestionNumbering', 43 if kind == 'self_num' else 44)
    if kind == 'mutual_num':
        _style(doc, 'OuterNumbering', 43)
        _linked(doc, num_id=44, style_id='OuterNumbering')
    _linked(doc)
    _number(doc.add_paragraph('正文'), num_id=43)
    with pytest.raises(BadRequestError, match='循环'):
        _extract(doc, tmp_path)


def test_excessive_link_depth_is_bounded_without_recursion_error(tmp_path):
    doc = Document()
    _definition(doc, _level())
    for num_id in range(43, 172):
        _style(doc, f'Link{num_id}', num_id + 1 if num_id < 171 else 42)
        _linked(doc, num_id=num_id, style_id=f'Link{num_id}')
    _number(doc.add_paragraph('正文'), num_id=43)
    with pytest.raises(BadRequestError, match='层数超过限制'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('parent', ['valid', 'cycle'])
def test_numbering_style_cannot_inherit_missing_num_id(tmp_path, parent):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'QuestionNumbering', base='ParentNumbering')
    _style(doc, 'ParentNumbering', 42 if parent == 'valid' else None,
           base='QuestionNumbering' if parent == 'cycle' else None)
    _linked(doc)
    _number(doc.add_paragraph('正文'), num_id=43)
    with pytest.raises(BadRequestError, match='无有效编号定义'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('parent', ['missing', 'self'])
def test_numbering_style_with_own_num_id_ignores_broken_based_on(tmp_path, parent):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'QuestionNumbering', 42,
           base='Absent' if parent == 'missing' else 'QuestionNumbering')
    _linked(doc)
    _number(doc.add_paragraph('正文'), num_id=43)
    assert _extract(doc, tmp_path) == '1. 正文'


def test_concrete_style_back_reference_does_not_create_a_cycle(tmp_path):
    doc = Document()
    _definition(doc, _level())
    abstract = doc.part.numbering_part.element.find(f'{qn("w:abstractNum")}[@{qn("w:abstractNumId")}="42"]')
    abstract.append(parse_xml(f'<w:styleLink {nsdecls("w")} w:val="QuestionNumbering"/>'))
    _style(doc, 'QuestionNumbering', 42)
    _linked(doc)
    _number(doc.add_paragraph('正文'), num_id=43)
    assert _extract(doc, tmp_path) == '1. 正文'


def test_link_preserves_style_level_association_and_direct_override(tmp_path):
    doc = Document()
    _definition(doc, _level() + _level(1, 'upperLetter', '%2.', '<w:pStyle w:val="Options"/>'))
    _style(doc, 'QuestionNumbering', 42)
    _linked(doc)
    _style(doc, 'Options', 43, kind='paragraph')
    doc.add_paragraph('选项一', style='Options')
    paragraph = doc.add_paragraph('题干', style='Options')
    _number(paragraph, num_id=43, level=0)
    doc.add_paragraph('选项二', style='Options')
    assert _extract(doc, tmp_path).splitlines() == ['A. 选项一', '1. 题干', 'A. 选项二']
