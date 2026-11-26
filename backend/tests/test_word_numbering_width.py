"""全半角十进制自动题号须保留源文本并完成实际文档导入。"""
import pytest
from docx import Document

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, split_for_chunks
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style
from tests.test_smart_doc_commit_integrity import smart_doc_env


@pytest.mark.parametrize('fmt,labels', [
    ('decimalFullWidth', ['０', '９', '１０', '９９', '１００', '９９９']),
    ('decimalHalfWidth', ['0', '9', '10', '99', '100', '999']),
])
@pytest.mark.parametrize('start,at', [(0, 0), (9, 1), (10, 2), (99, 3), (100, 4), (999, 5)])
def test_decimal_width_labels_preserve_literal_template(tmp_path, fmt, labels, start, at):
    doc = Document()
    _definition(doc, _level(fmt=fmt, text='第%1题（组2）'), start_override=start)
    _number(doc.add_paragraph('原文含１与2。'))
    assert _extract(doc, tmp_path) == f'第{labels[at]}题（组2） 原文含１与2。'


@pytest.mark.parametrize('fmt,labels', [('decimalFullWidth', ('９', '１０')), ('decimalHalfWidth', ('9', '10'))])
@pytest.mark.parametrize('suffix,separator', [('space', ' '), ('tab', '\t'), ('nothing', '')])
def test_width_questions_keep_suffix_and_reach_common_splitter(tmp_path, fmt, labels, suffix, separator):
    doc = Document()
    level = _level(fmt=fmt, text='%1．').replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=9)
    for content in ('计算１+2。', '求３+4。'):
        _number(doc.add_paragraph(content))
    text = _extract(doc, tmp_path)
    assert text.splitlines() == [f'{labels[0]}．{separator}计算１+2。', f'{labels[1]}．{separator}求３+4。']
    assert expected_questions(text) == 2
    assert len(split_for_chunks(text)) == 2
    assert [question.content for question in _heuristic_parse(text)] == ['计算１+2。', '求３+4。']


@pytest.mark.parametrize('fmt', ['decimalFullWidth', 'decimalHalfWidth'])
def test_linked_width_questions_restart_letter_options(tmp_path, fmt):
    doc = Document()
    _definition(doc, _level(fmt=fmt) + _level(1, 'upperLetter', '%2.'))
    _style(doc, 'Numbers', 42)
    _linked(doc, style_id='Numbers')
    for content in ('请选择１。', '请选择２。'):
        _number(doc.add_paragraph(content), num_id=43)
        for option in ('甲', '乙'):
            _number(doc.add_paragraph(option), num_id=43, level=1)
        doc.add_paragraph('答案：A')
    questions = _heuristic_parse(_extract(doc, tmp_path))
    assert [question.content for question in questions] == ['请选择１。', '请选择２。']
    assert [question.options for question in questions] == [['A. 甲', 'B. 乙']] * 2
    assert [question.answer for question in questions] == ['A', 'A']


@pytest.mark.parametrize('legal,expected', [(False, '１.2)'), (True, '1.2)')])
def test_composite_width_labels_and_legal_numbering(tmp_path, legal, expected):
    doc = Document()
    _definition(doc, _level(fmt='decimalFullWidth') + _level(1, 'decimalHalfWidth', '%1.%2)',
                '<w:isLgl/>' if legal else ''))
    _number(doc.add_paragraph('父级'))
    _number(doc.add_paragraph('子级一'), level=1)
    _number(doc.add_paragraph('子级二'), level=1)
    assert _extract(doc, tmp_path).splitlines()[-1] == f'{expected} 子级二'


@pytest.mark.parametrize('fmt', ['decimalFullWidth', 'decimalHalfWidth'])
def test_negative_width_counter_stays_explicitly_unsupported(tmp_path, fmt):
    doc = Document()
    _definition(doc, _level(fmt=fmt), start_override=-1)
    _number(doc.add_paragraph('正文'))
    with pytest.raises(BadRequestError, match='编号格式 ' + fmt):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('fmt', ['decimalFullWidth2', 'chineseLegalSimplified', 'decimalEnclosedParen'])
def test_other_special_formats_are_not_approximated(tmp_path, fmt):
    doc = Document()
    _definition(doc, _level(fmt=fmt, text='固定标签'))
    _number(doc.add_paragraph('正文'))
    with pytest.raises(BadRequestError, match='编号格式 ' + fmt):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('fmt', ['decimalFullWidth', 'decimalHalfWidth'])
async def test_width_numbering_survives_persistent_draft_and_confirmation(smart_doc_env, monkeypatch, fmt):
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
    doc = Document()
    _definition(doc, _level(fmt=fmt, text='%1．'))
    expected = [('计算１+2。', '3', '保留原式１+2。'), ('求３+4。', '7', '保留原式３+4。')]
    for content, answer, explanation in expected:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
        doc.add_paragraph('解析：' + explanation)
    source = BytesIO()
    doc.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='width.docx', file=source), _owner())).data
    assert [q['content_full'] for q in preview['questions']] == [item[0] for item in expected]
    sid = preview['session_id']
    api._smart_doc_sessions.clear()
    draft = (await api.get_document_draft(sid, _owner())).data
    assert [q['content_full'] for q in draft['questions']] == [item[0] for item in expected]
    body = await reviewed_doc_body(sid, indices=[1, 2])
    first = await api.smart_doc_confirm(body, _owner())
    retry = await api.smart_doc_confirm(body, _owner())
    assert first.data.success == 2
    assert first.data.import_id == retry.data.import_id
    async with maker() as db:
        questions = (await db.execute(select(Question).order_by(Question.id))).scalars().all()
        details = [(await get_question(question.id, db)).data for question in questions]
        assert [(q.content, q.answer, q.explanation) for q in details] == expected
