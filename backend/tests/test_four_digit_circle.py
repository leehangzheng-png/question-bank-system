"""圈号四位回退必须贯穿提取、切题、持久审核，不能绕过原有边界。"""
import pytest
from docx import Document

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, split_for_chunks
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style
from tests.test_smart_doc_commit_integrity import smart_doc_env

FORMATS = ['decimalEnclosedCircle', 'decimalEnclosedCircleChinese']


@pytest.mark.parametrize('fmt', FORMATS)
@pytest.mark.parametrize('start,labels', [(999, ('999', '1000')), (9998, ('9998', '9999'))])
@pytest.mark.parametrize('suffix,separator', [('space', ' '), ('tab', '\t'), ('nothing', '')])
def test_four_digit_circle_transition_preserves_text_and_questions(tmp_path, fmt, start, labels, suffix, separator):
    doc = Document()
    level = _level(fmt=fmt, text='%1、').replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=start)
    for content, answer in [('计算①。', '甲'), ('计算⑳。', '乙')]:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
    text = _extract(doc, tmp_path)
    assert text.splitlines() == [f'{labels[0]}、{separator}计算①。', '答案：甲',
                                f'{labels[1]}、{separator}计算⑳。', '答案：乙']
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [('计算①。', '甲'), ('计算⑳。', '乙')]


@pytest.mark.parametrize('fmt', FORMATS)
@pytest.mark.parametrize('template', ['%1', '组%1：', '%1.%1.', '固定标签'])
def test_four_digit_circle_requires_cuttable_template(tmp_path, fmt, template):
    doc = Document()
    _definition(doc, _level(fmt=fmt, text=template), start_override=1000)
    _number(doc.add_paragraph('题干。'))
    with pytest.raises(BadRequestError, match='带圈.*模板'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('fmt', FORMATS)
@pytest.mark.parametrize('template', ['第%1题', 'Q%1．'])
def test_explicit_circle_shell_preserves_unknown_answer(tmp_path, fmt, template):
    doc = Document()
    _definition(doc, _level(fmt=fmt, text=template), start_override=1000)
    _number(doc.add_paragraph('求结果。'))
    question, = _heuristic_parse(_extract(doc, tmp_path))
    assert (question.content, question.answer) == ('求结果。', '')


@pytest.mark.parametrize('fmt', FORMATS)
@pytest.mark.parametrize('legal', [False, True])
@pytest.mark.parametrize('template,accepted', [('%2.（组%1）', True), ('%1', False)])
def test_four_digit_parent_reference_keeps_legal_guard(tmp_path, fmt, legal, template, accepted):
    doc = Document()
    _definition(doc, _level(fmt=fmt) + _level(1, text=template,
                extra='<w:isLgl/>' if legal else ''), start_override=1000)
    _number(doc.add_paragraph('计算甲。'), level=1)
    doc.add_paragraph('答案：甲')
    if accepted:
        question, = _heuristic_parse(_extract(doc, tmp_path))
        assert (question.content, question.answer) == ('（组1000） 计算甲。', '甲')
    else:
        with pytest.raises(BadRequestError, match='带圈.*模板'):
            _extract(doc, tmp_path)


@pytest.mark.parametrize('fmt', FORMATS)
def test_circle_counter_overflow_rejects_whole_document(tmp_path, fmt):
    doc = Document()
    _definition(doc, _level(fmt=fmt), start_override=9999)
    for content in ('甲。', '乙。'):
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：甲')
    with pytest.raises(BadRequestError, match='编号格式 ' + fmt):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('fmt', FORMATS)
def test_four_digit_circle_without_answer_remains_ambiguous(tmp_path, fmt):
    doc = Document()
    _definition(doc, _level(fmt=fmt), start_override=1000)
    _number(doc.add_paragraph('求结果。'))
    with pytest.raises(BadRequestError, match='四位.*歧义'):
        _heuristic_parse(_extract(doc, tmp_path))


@pytest.mark.parametrize('fmt', FORMATS)
@pytest.mark.parametrize('template', ['%1.', 'Q%1'])
def test_four_digit_circle_touching_numeric_body_rejects(tmp_path, fmt, template):
    doc = Document()
    level = _level(fmt=fmt, text=template).replace('w:val="space"', 'w:val="nothing"')
    _definition(doc, level, start_override=1000)
    _number(doc.add_paragraph('5+3是多少？'))
    doc.add_paragraph('答案：8')
    with pytest.raises(BadRequestError, match='自动题号.*间隔'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('fmt', FORMATS)
def test_linked_four_digit_circle_restarts_option_numbers(tmp_path, fmt):
    doc = Document()
    _definition(doc, _level(fmt=fmt) + _level(1, 'upperLetter', '%2.'), start_override=999)
    _style(doc, 'FourDigitCircle', 42)
    _linked(doc, style_id='FourDigitCircle')
    for content in ('选择甲。', '选择乙。'):
        _number(doc.add_paragraph(content), num_id=43)
        for option in ('甲', '乙'):
            _number(doc.add_paragraph(option), num_id=43, level=1)
        doc.add_paragraph('答案：A')
    questions = _heuristic_parse(_extract(doc, tmp_path))
    assert [(q.content, q.options, q.answer) for q in questions] == [
        ('选择甲。', ['A. 甲', 'B. 乙'], 'A'), ('选择乙。', ['A. 甲', 'B. 乙'], 'A')]


@pytest.mark.parametrize('fmt', FORMATS)
async def test_four_digit_circle_persistent_import(smart_doc_env, monkeypatch, fmt):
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
    _definition(doc, _level(fmt=fmt), start_override=999)
    expected = [('计算甲。', '甲', '保留①和1000.5。'), ('计算乙。', '乙', '保留⑳和2026.10.27。')]
    for content, answer, explanation in expected:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
        doc.add_paragraph('解析：' + explanation)
    source = BytesIO()
    doc.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='four-digit-circle.docx', file=source), _owner())).data
    assert [q['content_full'] for q in preview['questions']] == [item[0] for item in expected]
    sid = preview['session_id']
    api._smart_doc_sessions.clear()
    draft = (await api.get_document_draft(sid, _owner())).data
    assert [q['content_full'] for q in draft['questions']] == [item[0] for item in expected]
    body = await reviewed_doc_body(sid, indices=[1, 2])
    first = await api.smart_doc_confirm(body, _owner())
    retry = await api.smart_doc_confirm(body, _owner())
    assert first.data.success == 2 and first.data.import_id == retry.data.import_id
    async with maker() as db:
        questions = (await db.execute(select(Question).order_by(Question.id))).scalars().all()
        details = [(await get_question(question.id, db)).data for question in questions]
        assert [(q.content, q.answer, q.explanation) for q in details] == expected
