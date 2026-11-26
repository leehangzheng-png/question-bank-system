"""分组花括号及注释须进入真实 Word 文本提取链路。"""
import pytest
from docx import Document
from docx.oxml import parse_xml

from app.services.smart_doc_parser import SmartDocParser
from app.services.omml_math import omml_to_latex
from app.exceptions import BadRequestError
from tests.test_document_recognition import MATH
from tests.test_smart_doc_commit_integrity import smart_doc_env


def group(properties='', body='<m:r><m:t>x+y</m:t></m:r>'):
    return f'<m:groupChr><m:groupChrPr>{properties}</m:groupChrPr><m:e>{body}</m:e></m:groupChr>'


@pytest.mark.parametrize('xml,expected', [
    (group(), r'\underbrace{x+y}'),
    (group('<m:chr m:val="⏞"/><m:pos m:val="top"/><m:vertJc m:val="bot"/>'),
     r'\overbrace{x+y}'),
    ('<m:limLow><m:e>' + group() + '</m:e><m:lim><m:r><m:t>n</m:t></m:r></m:lim></m:limLow>',
     r'\underset{n}{\underbrace{x+y}}'),
])
def test_word_group_character_and_centered_label(tmp_path, xml, expected):
    document = Document()
    paragraph = document.add_paragraph('1. 化简')
    paragraph._p.append(parse_xml(f'<m:oMath {MATH}>{xml}</m:oMath>'))
    paragraph.add_run('的值')
    path = tmp_path / 'group.docx'
    document.save(path)
    extracted = SmartDocParser()._parse_docx(path)
    assert extracted[0] == f'1. 化简${expected}$的值'
    assert extracted.metadata['formula_count'] == 1
    assert extracted[1] == []


@pytest.mark.parametrize('properties,expected', [
    ('<m:pos/>', r'\underbrace{x+y}'),
    ('<m:chr m:val="⏟"/><m:pos m:val="bot"/><m:vertJc m:val="top"/>', r'\underbrace{x+y}'),
    ('<m:chr m:val="⏞"/><m:pos m:val="top"/><m:vertJc/>', r'\overbrace{x+y}'),
    ('<m:chr/>', '{x+y}'),
    ('<m:chr m:val=""/>', '{x+y}'),
])
def test_group_properties_distinguish_absent_and_empty_values(properties, expected):
    assert omml_to_latex(parse_xml(f'<m:oMath {MATH}>{group(properties)}</m:oMath>')) == expected


@pytest.mark.parametrize('properties', [
    '<m:chr m:val="↑"/>', '<m:chr m:val="?"/>',
    '<m:chr m:val="⏞"/>', '<m:pos m:val="top"/>',
    '<m:pos m:val="middle"/>', '<m:vertJc m:val="middle"/>',
    '<m:vertJc/>', '<m:vertJc m:val="bot"/>',
    '<m:chr m:val="⏞"/><m:pos m:val="top"/><m:vertJc m:val="top"/>',
])
def test_unsupported_group_shape_or_baseline_is_explicit(properties):
    with pytest.raises(BadRequestError, match='分组'):
        omml_to_latex(parse_xml(f'<m:oMath {MATH}>{group(properties)}</m:oMath>'))


@pytest.mark.parametrize('xml', [
    '<m:groupChr/>', '<m:groupChr><m:e/><m:e/></m:groupChr>',
    '<m:groupChr><m:e/><m:unknown/></m:groupChr>',
])
def test_malformed_group_does_not_discard_unrecognized_content(xml):
    with pytest.raises(BadRequestError, match='分组'):
        omml_to_latex(parse_xml(f'<m:oMath {MATH}>{xml}</m:oMath>'))


def test_unknown_structure_inside_group_still_rejects():
    with pytest.raises(BadRequestError, match='unknown'):
        omml_to_latex(parse_xml(f'<m:oMath {MATH}>{group(body="<m:unknown/>")}</m:oMath>'))


def test_nested_group_labels_and_fraction_keep_full_structure():
    under = '<m:limLow><m:e>' + group() + '</m:e><m:lim><m:r><m:t>n</m:t></m:r></m:lim></m:limLow>'
    over = '<m:limUpp><m:e>' + group('<m:chr m:val="⏞"/><m:pos m:val="top"/><m:vertJc m:val="bot"/>') + '</m:e><m:lim><m:r><m:t>m</m:t></m:r></m:lim></m:limUpp>'
    xml = f'<m:oMath {MATH}><m:f><m:num>{over}</m:num><m:den>{under}</m:den></m:f></m:oMath>'
    assert omml_to_latex(parse_xml(xml)) == r'\frac{\overset{m}{\overbrace{x+y}}}{\underset{n}{\underbrace{x+y}}}'


@pytest.mark.parametrize('properties', [
    '<m:chr m:val="⏟"/><m:chr m:val="⏞"/>', '<m:pos/><m:pos m:val="top"/>',
    '<m:unknown/>',
])
def test_invalid_group_properties_do_not_silently_choose_a_value(properties):
    with pytest.raises(BadRequestError, match='分组'):
        omml_to_latex(parse_xml(f'<m:oMath {MATH}>{group(properties)}</m:oMath>'))


def test_absent_property_container_preserves_nested_fraction():
    xml = f'<m:oMath {MATH}><m:groupChr><m:e><m:f><m:num><m:r><m:t>a</m:t></m:r></m:num><m:den><m:r><m:t>b</m:t></m:r></m:den></m:f></m:e></m:groupChr></m:oMath>'
    assert omml_to_latex(parse_xml(xml)) == r'\underbrace{\frac{a}{b}}'


@pytest.mark.parametrize('name,value', [('chr','⏟'), ('pos','bot'), ('vertJc','top')])
def test_group_property_leaf_cannot_hide_formula_content(name, value):
    properties = f'<m:{name} m:val="{value}"><m:unknown><m:r><m:t>LOST</m:t></m:r></m:unknown></m:{name}>'
    with pytest.raises(BadRequestError, match='分组'):
        omml_to_latex(parse_xml(f'<m:oMath {MATH}>{group(properties)}</m:oMath>'))


@pytest.mark.parametrize('answer', [r'$\underbrace{x+y}$', [r'$\underbrace{x+y}$'],
                                  [[r'$\underbrace{x+y}$']]])
def test_fidelity_reads_answer_formulas_without_json_escaping(answer):
    from app.services.document_fidelity import _fields, _formulas
    assert _formulas(_fields({'answer': answer})) == _formulas(r'$\underbrace{x+y}$')


@pytest.mark.parametrize('merge', ['none', 'horizontal', 'vertical'])
def test_word_table_keeps_every_distinct_cell_and_merged_cell_once(tmp_path, merge):
    document = Document()
    document.add_paragraph('1. 表格中的各项')
    table = document.add_table(rows=8, cols=3)
    if merge == 'horizontal':
        table.cell(0,0).merge(table.cell(0,1))
    elif merge == 'vertical':
        table.cell(0,0).merge(table.cell(1,0))
    seen, expected = set(), []
    for row in table.rows:
        for cell in row.cells:
            if cell._tc in seen:
                continue
            seen.add(cell._tc)
            label = 'cell' + str(len(expected))
            expected.append(label)
            cell.paragraphs[0]._p.append(parse_xml(f'<m:oMath {MATH}><m:sSup><m:e><m:r><m:t>{label}</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup></m:oMath>'))
    path = tmp_path / 'table-formulas.docx'
    document.save(path)
    extracted = SmartDocParser()._parse_docx(path)
    assert extracted.metadata['formula_count'] == len(expected)
    assert extracted[0] == '1. 表格中的各项\n' + '\n'.join('${' + label + '}^{2}$' for label in expected)


@pytest.mark.asyncio
@pytest.mark.parametrize('properties,formula', [('', r'\underbrace{x+y}')] + [
    (f'<m:chr m:val="{char}"/><m:pos m:val="{position}"/><m:vertJc m:val="{baseline}"/>',
     '\\' + prefix + suffix + '{x+y}')
    for char, suffix in [('←','leftarrow'), ('→','rightarrow'), ('↔','leftrightarrow')]
    for position, baseline, prefix in [('top','bot','over'), ('bot','top','under')]])
async def test_group_formulas_survive_draft_review_confirmation_and_detail(smart_doc_env, monkeypatch, properties, formula):
    from io import BytesIO
    from fastapi import UploadFile
    from sqlalchemy import select
    from app.api import imports as api
    from app.api.questions import get_question
    from app.models.question import Question
    from app.services.smart_parse_service import SmartParseService
    from tests.test_smart_doc_commit_integrity import _owner
    from tests.document_review_fixtures import reviewed_doc_body

    maker, _, _ = smart_doc_env
    monkeypatch.setattr(SmartParseService, '_api_key', property(lambda _: ''))
    document = Document()
    for prefix, math in [('1. 求', group(properties)), ('答案：', group(properties)),
                         ('解析：按分组计算', '<m:limLow><m:e>' + group(properties) + '</m:e><m:lim><m:r><m:t>n</m:t></m:r></m:lim></m:limLow>')]:
        document.add_paragraph(prefix)._p.append(parse_xml(f'<m:oMath {MATH}>{math}</m:oMath>'))
    source = BytesIO()
    document.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='group.docx', file=source), _owner())).data
    assert preview['extraction']['formula_count'] == 3
    expected = {'content_full': '求$' + formula + '$', 'answer': '$' + formula + '$',
                'explanation': r'按分组计算$\underset{n}{' + formula + '}$'}
    for key, value in expected.items():
        assert preview['questions'][0][key] == value
    sid = preview['session_id']
    api._smart_doc_sessions.clear()
    draft = (await api.get_document_draft(sid, _owner())).data
    for key, value in expected.items():
        assert draft['questions'][0][key] == value
    body = await reviewed_doc_body(sid, indices=[1])
    first = await api.smart_doc_confirm(body, _owner())
    retry = await api.smart_doc_confirm(body, _owner())
    assert first.data.success == 1
    assert first.data.import_id == retry.data.import_id
    async with maker() as db:
        question = (await db.execute(select(Question))).scalar_one()
        detail = (await get_question(question.id, db)).data
        assert detail.content == expected['content_full']
        assert detail.answer == expected['answer']
        assert detail.explanation == expected['explanation']
