"""实际 DOCX 中编号 ID 的唯一性、数值身份和计数一致性。"""
from copy import deepcopy

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

from app.exceptions import BadRequestError
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style


def _duplicate(doc, kind, alias='42', reverse=False):
    root = doc.part.numbering_part.element
    attr = 'numId' if kind == 'num' else 'abstractNumId'
    original = root.find(f'{qn("w:" + kind)}[@{qn("w:" + attr)}="42"]')
    duplicate = deepcopy(original)
    duplicate.set(qn('w:' + attr), alias)
    if kind == 'num':
        duplicate.append(parse_xml(f'<w:lvlOverride {nsdecls("w")} w:ilvl="0">'
                                   '<w:startOverride w:val="7"/></w:lvlOverride>'))
    else:
        duplicate.find('.//' + qn('w:numFmt')).set(qn('w:val'), 'upperLetter')
    root.insert(root.index(original), duplicate) if reverse else root.append(duplicate)


@pytest.mark.parametrize('kind', ['num', 'abstractNum'])
@pytest.mark.parametrize('alias', ['42', '042', '+42'])
@pytest.mark.parametrize('reverse', [False, True])
def test_referenced_duplicate_ids_are_rejected(tmp_path, kind, alias, reverse):
    doc = Document()
    _definition(doc, _level())
    _duplicate(doc, kind, alias, reverse)
    _number(doc.add_paragraph('计算一加一。'))
    with pytest.raises(BadRequestError, match='编号.*ID.*重复'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('kind', ['num', 'abstractNum'])
def test_style_links_also_reject_duplicate_source_ids(tmp_path, kind):
    doc = Document()
    _definition(doc, _level())
    _duplicate(doc, kind)
    _style(doc, 'LinkedNumbers', '042')
    _linked(doc, style_id='LinkedNumbers')
    _number(doc.add_paragraph('正文'), num_id=43)
    with pytest.raises(BadRequestError, match='编号.*ID.*重复'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('kind', ['num', 'abstractNum'])
def test_unused_duplicate_ids_do_not_block_other_lists(tmp_path, kind):
    doc = Document()
    _definition(doc, _level())
    _duplicate(doc, kind)
    _definition(doc, _level(), num_id=50)
    doc.add_paragraph('手工正文')
    _number(doc.add_paragraph('正常题干'), num_id=50)
    assert _extract(doc, tmp_path).splitlines() == ['手工正文', '1. 正常题干']


@pytest.mark.parametrize('alias', ['042', '+42', ' 42 '])
@pytest.mark.parametrize('alias_at', ['definition', 'reference'])
def test_numeric_aliases_resolve_num_and_abstract_ids(tmp_path, alias, alias_at):
    doc = Document()
    _definition(doc, _level(), num_id=alias if alias_at == 'definition' else 42)
    root = doc.part.numbering_part.element
    num = root.find(f'{qn("w:num")}[@{qn("w:numId")}="{alias if alias_at == "definition" else 42}"]')
    num.find(qn('w:abstractNumId')).set(qn('w:val'), '42' if alias_at == 'definition' else alias)
    _number(doc.add_paragraph('正文'), num_id=42 if alias_at == 'definition' else alias)
    assert _extract(doc, tmp_path) == '1. 正文'


def test_aliases_share_counter_but_distinct_instances_do_not(tmp_path):
    doc = Document()
    _definition(doc, _level())
    root = doc.part.numbering_part.element
    root.append(parse_xml(f'<w:num {nsdecls("w")} w:numId="43"><w:abstractNumId w:val="042"/></w:num>'))
    for num_id in ('42', '043', '042', '+42', '43'):
        _number(doc.add_paragraph('正文'), num_id=num_id)
    assert _extract(doc, tmp_path).splitlines() == ['1. 正文', '1. 正文', '2. 正文', '3. 正文', '2. 正文']


@pytest.mark.parametrize('zero', ['00', '+0', ' 0 '])
def test_zero_alias_disables_inherited_numbering(tmp_path, zero):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'Questions', 42, kind='paragraph')
    doc.add_paragraph('一', style='Questions')
    _number(doc.add_paragraph('不编号', style='Questions'), num_id=zero)
    doc.add_paragraph('二', style='Questions')
    assert _extract(doc, tmp_path).splitlines() == ['1. 一', '不编号', '2. 二']


def test_zero_abstract_id_is_not_disabled(tmp_path):
    doc = Document()
    _definition(doc, _level())
    root = doc.part.numbering_part.element
    # The standard template already owns abstract ID zero; use our controlled definition.
    for element in list(root):
        if element.tag == qn('w:abstractNum') and element.get(qn('w:abstractNumId')) == '0':
            root.remove(element)
    abstract = root.find(f'{qn("w:abstractNum")}[@{qn("w:abstractNumId")}="42"]')
    abstract.set(qn('w:abstractNumId'), '00')
    num = root.find(f'{qn("w:num")}[@{qn("w:numId")}="42"]')
    num.find(qn('w:abstractNumId')).set(qn('w:val'), '+0')
    _number(doc.add_paragraph('正文'))
    assert _extract(doc, tmp_path) == '1. 正文'


def test_aliased_style_link_cycle_is_detected(tmp_path):
    doc = Document()
    _style(doc, 'LoopNumbers', '+043')
    _linked(doc, style_id='LoopNumbers')
    _number(doc.add_paragraph('正文'), num_id=43)
    with pytest.raises(BadRequestError, match='循环'):
        _extract(doc, tmp_path)


def test_missing_abstract_reference_cannot_match_missing_definition_id(tmp_path):
    doc = Document()
    _definition(doc, _level())
    root = doc.part.numbering_part.element
    abstract = root.find(f'{qn("w:abstractNum")}[@{qn("w:abstractNumId")}="42"]')
    del abstract.attrib[qn('w:abstractNumId')]
    num = root.find(f'{qn("w:num")}[@{qn("w:numId")}="42"]')
    num.remove(num.find(qn('w:abstractNumId')))
    _number(doc.add_paragraph('正文'))
    with pytest.raises(BadRequestError, match='编号.*缺失'):
        _extract(doc, tmp_path)
