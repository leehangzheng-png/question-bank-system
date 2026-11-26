"""编号层级不可由 XML 顺序静默决定；通过实际 DOCX 提取验证。"""
import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

from app.exceptions import BadRequestError
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style


@pytest.mark.parametrize('linked', [False, True])
@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('duplicate_index', ['0', '00'])
def test_duplicate_abstract_levels_rejected(tmp_path, linked, reverse, duplicate_index):
    doc = Document()
    levels = [_level(), _level(duplicate_index, 'upperLetter')]
    _definition(doc, ''.join(reversed(levels) if reverse else levels))
    if linked:
        _style(doc, 'NumberingLink', 42)
        _linked(doc, style_id='NumberingLink')
    _number(doc.add_paragraph('计算一加一。'), num_id=43 if linked else 42)
    with pytest.raises(BadRequestError, match='编号.*层级.*重复'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('duplicate_index', ['0', '00'])
def test_duplicate_overrides_rejected(tmp_path, reverse, duplicate_index):
    doc = Document()
    _definition(doc, _level())
    _style(doc, 'NumberingLink', 42)
    overrides = [
        '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="4"/></w:lvlOverride>',
        f'<w:lvlOverride w:ilvl="{duplicate_index}">{_level(fmt="upperLetter")}</w:lvlOverride>',
    ]
    _linked(doc, style_id='NumberingLink', override=''.join(reversed(overrides) if reverse else overrides))
    _number(doc.add_paragraph('计算一加一。'), num_id=43)
    with pytest.raises(BadRequestError, match='编号.*层级.*重复'):
        _extract(doc, tmp_path)


def _styled_document(*, ambiguous=False, inherited_ilvl=False):
    doc = Document()
    binding = '<w:pStyle w:val="Questions"/>'
    _definition(doc, _level(extra=binding if ambiguous else '') + _level(1, 'upperLetter', '%2.', binding))
    _style(doc, 'Questions', 42, kind='paragraph')
    if inherited_ilvl:
        numpr = doc.styles['Questions'].element.find('.//' + qn('w:numPr'))
        numpr.insert(0, parse_xml(f'<w:ilvl {nsdecls("w")} w:val="0"/>'))
    _style(doc, 'ChildQuestions', base='Questions', kind='paragraph')
    return doc


@pytest.mark.parametrize('style', ['Questions', 'ChildQuestions'])
@pytest.mark.parametrize('inherited_ilvl', [False, True])
def test_ambiguous_style_binding_rejected(tmp_path, style, inherited_ilvl):
    doc = _styled_document(ambiguous=True, inherited_ilvl=inherited_ilvl)
    doc.add_paragraph('题干', style=style)
    with pytest.raises(BadRequestError, match='编号.*样式.*多个层级'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('style', ['Questions', 'ChildQuestions'])
def test_style_ilvl_does_not_override_unique_style_binding(tmp_path, style):
    doc = _styled_document(inherited_ilvl=True)
    doc.add_paragraph('甲', style=style)
    doc.add_paragraph('乙', style=style)
    assert _extract(doc, tmp_path).splitlines() == ['A. 甲', 'B. 乙']


@pytest.mark.parametrize('level,expected', [(0, '1.'), (1, 'A.')])
def test_direct_level_resolves_style_ambiguity(tmp_path, level, expected):
    doc = _styled_document(ambiguous=True, inherited_ilvl=True)
    paragraph = doc.add_paragraph('题干', style='ChildQuestions')
    # Only ilvl is direct; numId remains inherited from the parent style.
    paragraph._p.get_or_add_pPr().append(parse_xml(
        f'<w:numPr {nsdecls("w")}><w:ilvl w:val="{level}"/></w:numPr>'))
    assert _extract(doc, tmp_path) == f'{expected} 题干'


def test_unused_ambiguous_definition_does_not_block_manual_numbering(tmp_path):
    doc = Document()
    _definition(doc, _level() + _level())
    doc.add_paragraph('1. 计算一加一。')
    assert _extract(doc, tmp_path) == '1. 计算一加一。'


def test_unique_child_binding_takes_precedence_over_ambiguous_parent(tmp_path):
    doc = _styled_document(ambiguous=True)
    abstract = doc.part.numbering_part.element.find(
        f'{qn("w:abstractNum")}[@{qn("w:abstractNumId")}="42"]')
    abstract.append(parse_xml(f'<w:lvl {nsdecls("w")} w:ilvl="2"><w:start w:val="1"/>'
                              '<w:numFmt w:val="lowerRoman"/><w:lvlText w:val="%3)"/>'
                              '<w:suff w:val="space"/><w:pStyle w:val="ChildQuestions"/></w:lvl>'))
    doc.add_paragraph('正文', style='ChildQuestions')
    assert _extract(doc, tmp_path) == 'i) 正文'
