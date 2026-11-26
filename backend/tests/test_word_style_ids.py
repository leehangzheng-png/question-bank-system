"""重复样式不能因 XML 顺序或 python-docx 类型回退而丢失编号。"""
from copy import deepcopy

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

from app.exceptions import BadRequestError
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style


def _paragraph(doc, style_id, content='正文'):
    paragraph = doc.add_paragraph(content)
    paragraph._p.get_or_add_pPr().append(parse_xml(
        f'<w:pStyle {nsdecls("w")} w:val="{style_id}"/>'))
    return paragraph


def _duplicate_style(doc, style_id, kind, reverse):
    root = doc.styles.element
    original = root.find(f'{qn("w:style")}[@{qn("w:styleId")}="{style_id}"]')
    duplicate = deepcopy(original)
    if kind != 'same':
        duplicate.set(qn('w:type'), kind)
    ppr = duplicate.find(qn('w:pPr'))
    if ppr is not None:
        duplicate.remove(ppr)
    duplicate.append(parse_xml(f'<w:pPr {nsdecls("w")}><w:numPr><w:numId w:val="43"/></w:numPr></w:pPr>'))
    if reverse:
        root.insert(root.index(original), duplicate)
    else:
        root.append(duplicate)


@pytest.mark.parametrize('route', ['paragraph', 'parent', 'default', 'numbering_link'])
@pytest.mark.parametrize('kind', ['same', 'character'])
@pytest.mark.parametrize('reverse', [False, True])
def test_referenced_duplicate_style_ids_rejected(tmp_path, route, kind, reverse):
    doc = Document()
    _definition(doc, _level())
    _definition(doc, _level(fmt='upperLetter'), num_id=43)
    style_id = 'Normal' if route == 'default' else 'DuplicateStyle'
    if route != 'default':
        _style(doc, style_id, 42, kind='numbering' if route == 'numbering_link' else 'paragraph')
    _duplicate_style(doc, style_id, kind, reverse)
    if route == 'numbering_link':
        _linked(doc, num_id=44, style_id=style_id)
        _number(doc.add_paragraph('正文'), num_id=44)
    elif route == 'parent':
        _style(doc, 'ChildStyle', base=style_id, kind='paragraph')
        _paragraph(doc, 'ChildStyle')
    elif route == 'default':
        doc.add_paragraph('正文')
    else:
        _paragraph(doc, style_id)
    with pytest.raises(BadRequestError, match='样式.*ID.*重复'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('kind', ['paragraph', 'numbering'])
def test_unused_duplicate_styles_leave_plain_and_numbered_text_readable(tmp_path, kind):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'UnusedStyle', 42, kind=kind)
    _duplicate_style(doc, 'UnusedStyle', 'same', False)
    doc.add_paragraph('普通正文')
    _number(doc.add_paragraph('题干'))
    assert _extract(doc, tmp_path).splitlines() == ['普通正文', '1. 题干']


@pytest.mark.parametrize('ids', [('42', '042'), ('Question', 'question')])
def test_style_ids_are_distinct_text_not_numeric_or_casefolded(tmp_path, ids):
    doc = Document()
    _definition(doc, _level())
    _definition(doc, _level(fmt='upperLetter'), num_id=43)
    for style_id, num_id in zip(ids, (42, 43)):
        _style(doc, style_id, num_id, kind='paragraph')
        _paragraph(doc, style_id)
    assert _extract(doc, tmp_path).splitlines() == ['1. 正文', 'A. 正文']


def test_missing_numbering_style_link_cannot_match_missing_style_id(tmp_path):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'MissingId', 42)
    element = doc.styles.element.find(f'{qn("w:style")}[@{qn("w:styleId")}="MissingId"]')
    del element.attrib[qn('w:styleId')]
    _linked(doc, style_id='MissingId')
    abstract = doc.part.numbering_part.element.find(f'{qn("w:abstractNum")}[@{qn("w:abstractNumId")}="43"]')
    del abstract.find(qn('w:numStyleLink')).attrib[qn('w:val')]
    _number(doc.add_paragraph('正文'), num_id=43)
    with pytest.raises(BadRequestError, match='样式缺失'):
        _extract(doc, tmp_path)


def test_numbering_style_ignored_parent_does_not_trigger_duplicate_check(tmp_path):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'UnusedParent', 42)
    _duplicate_style(doc, 'UnusedParent', 'same', False)
    _style(doc, 'UsedNumbers', 42, base='UnusedParent')
    _linked(doc, style_id='UsedNumbers')
    _number(doc.add_paragraph('正文'), num_id=43)
    assert _extract(doc, tmp_path) == '1. 正文'
