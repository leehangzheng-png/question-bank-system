"""Word 自动列表必须进入真实提取文本，不能吞掉题号/选项号。"""
import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.opc.constants import RELATIONSHIP_TYPE as RT

from app.exceptions import BadRequestError
from app.services.smart_doc_parser import SmartDocParser
from app.services.smart_parse_service import _heuristic_parse


def _definition(doc, levels, *, num_id=42, start_override=None):
    numbering = doc.part.numbering_part.element
    numbering.append(parse_xml(f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{num_id}">{levels}</w:abstractNum>'))
    override = (f'<w:lvlOverride w:ilvl="0"><w:startOverride w:val="{start_override}"/></w:lvlOverride>'
                if start_override is not None else '')
    numbering.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="{num_id}"><w:abstractNumId w:val="{num_id}"/>{override}</w:num>'))


def _level(index=0, fmt='decimal', text='%1.', extra=''):
    return (f'<w:lvl w:ilvl="{index}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/>'
            f'<w:lvlText w:val="{text}"/><w:suff w:val="space"/>{extra}</w:lvl>')


def _number(paragraph, num_id=42, level=0):
    paragraph._p.get_or_add_pPr().append(parse_xml(
        f'<w:numPr {nsdecls("w")}><w:ilvl w:val="{level}"/><w:numId w:val="{num_id}"/></w:numPr>'))


def _extract(doc, tmp_path):
    path = tmp_path / 'numbered.docx'
    doc.save(path)
    return SmartDocParser()._parse_docx(path)[0]


def test_automatic_question_numbers_reach_question_splitter(tmp_path):
    doc = Document()
    _definition(doc, _level())
    for content in ('计算一加一。', '计算二加二。'):
        _number(doc.add_paragraph(content))
    text = _extract(doc, tmp_path)
    assert text.splitlines() == ['1. 计算一加一。', '2. 计算二加二。']
    assert len(_heuristic_parse(text)) == 2


def test_multilevel_options_restart_after_next_question(tmp_path):
    doc = Document()
    _definition(doc, _level() + _level(1, 'upperLetter', '%2.'))
    for content in ('请选择一个值。', '请选择另一个值。'):
        _number(doc.add_paragraph(content))
        for option in ('一', '二', '三', '四'):
            _number(doc.add_paragraph(option), level=1)
    questions = _heuristic_parse(_extract(doc, tmp_path))
    assert len(questions) == 2
    assert [q.options for q in questions] == [['A. 一', 'B. 二', 'C. 三', 'D. 四']] * 2


def test_style_inheritance_start_override_and_numbering_disabled(tmp_path):
    doc = Document()
    _definition(doc, _level(), start_override=7)
    parent = doc.styles.add_style('NumberedParent', WD_STYLE_TYPE.PARAGRAPH)
    parent.element.get_or_add_pPr().append(parse_xml(
        f'<w:numPr {nsdecls("w")}><w:numId w:val="42"/></w:numPr>'))
    child = doc.styles.add_style('NumberedChild', WD_STYLE_TYPE.PARAGRAPH)
    child.base_style = parent
    doc.add_paragraph('第一题', style=child)
    paragraph = doc.add_paragraph('不编号', style=child)
    _number(paragraph, num_id=0)
    doc.add_paragraph('第二题', style=child)
    assert _extract(doc, tmp_path).splitlines() == ['7. 第一题', '不编号', '8. 第二题']


def test_unsupported_number_format_is_explicit_not_silently_lost(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt='chicago'))
    _number(doc.add_paragraph('题干'))
    with pytest.raises(BadRequestError, match='编号.*chicago'):
        _extract(doc, tmp_path)


def test_multilevel_composite_labels_and_never_restart(tmp_path):
    doc = Document()
    _definition(doc, _level() + _level(1, text='%1.%2)', extra='<w:lvlRestart w:val="0"/>'))
    for index in range(2):
        _number(doc.add_paragraph('大题'))
        _number(doc.add_paragraph('小题'), level=1)
    assert _extract(doc, tmp_path).splitlines() == ['1. 大题', '1.1) 小题', '2. 大题', '2.2) 小题']


def test_style_linked_level_is_used_when_style_has_no_ilvl(tmp_path):
    doc = Document()
    _definition(doc, _level() + _level(1, 'upperLetter', '%2.', '<w:pStyle w:val="Options"/>'))
    style = doc.styles.add_style('Options', WD_STYLE_TYPE.PARAGRAPH)
    style.element.get_or_add_pPr().append(parse_xml(
        f'<w:numPr {nsdecls("w")}><w:numId w:val="42"/></w:numPr>'))
    doc.add_paragraph('甲', style=style)
    doc.add_paragraph('乙', style=style)
    assert _extract(doc, tmp_path).splitlines() == ['A. 甲', 'B. 乙']


def test_full_level_override_and_independent_list_instance(tmp_path):
    doc = Document()
    _definition(doc, _level())
    numbering = doc.part.numbering_part.element
    numbering.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="43"><w:abstractNumId w:val="42"/>'
                               f'<w:lvlOverride w:ilvl="0">{_level(fmt="lowerRoman", text="%1)")}'
                               '<w:startOverride w:val="4"/></w:lvlOverride></w:num>'))
    for num_id in (42, 43, 42, 43):
        _number(doc.add_paragraph('正文'), num_id=num_id)
    assert _extract(doc, tmp_path).splitlines() == ['1. 正文', 'iv) 正文', '2. 正文', 'v) 正文']


def test_document_without_numbering_part_still_imports(tmp_path):
    doc = Document()
    for rel_id, relation in list(doc.part.rels.items()):
        if relation.reltype == RT.NUMBERING:
            doc.part.drop_rel(rel_id)
    doc.add_paragraph('1. 手写题号无需自动编号定义。')
    assert _extract(doc, tmp_path) == '1. 手写题号无需自动编号定义。'


def test_explicit_restart_only_triggers_on_the_specified_level(tmp_path):
    doc = Document()
    _definition(doc, _level() + _level(1, text='%2)')
                + _level(2, text='%3)', extra='<w:lvlRestart w:val="2"/>'))
    for level in (0, 1, 2, 2, 0, 2, 1, 2):
        _number(doc.add_paragraph('正文'), level=level)
    assert _extract(doc, tmp_path).splitlines() == [
        '1. 正文', '1) 正文', '1) 正文', '2) 正文', '2. 正文', '3) 正文', '1) 正文', '1) 正文']
