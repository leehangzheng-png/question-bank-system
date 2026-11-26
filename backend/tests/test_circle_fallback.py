"""圈号范围外的十进制回退必须保持题数、正文与模板边界。"""
import pytest
from docx import Document

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, split_for_chunks
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style
from tests.test_smart_doc_commit_integrity import smart_doc_env


@pytest.mark.parametrize('start,label', [(0, '0'), (21, '21'), (99, '99'), (100, '100'), (999, '999')])
def test_circle_fallback_label_and_body_are_exact(tmp_path, start, label):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle', text='%1.（组2）'), start_override=start)
    _number(doc.add_paragraph('保留正文①与21。'))
    assert _extract(doc, tmp_path) == f'{label}.（组2） 保留正文①与21。'


@pytest.mark.parametrize('start,labels', [(0, ('0', '①')), (20, ('⑳', '21')), (99, ('99', '100'))])
@pytest.mark.parametrize('suffix,separator', [('space', ' '), ('tab', '\t'), ('nothing', '')])
def test_circle_range_transition_keeps_questions(tmp_path, start, labels, suffix, separator):
    doc = Document()
    level = _level(fmt='decimalEnclosedCircle', text='%1、').replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=start)
    for body, answer in [('计算甲。', '甲'), ('计算乙。', '乙')]:
        _number(doc.add_paragraph(body))
        doc.add_paragraph('答案：' + answer)
    text = _extract(doc, tmp_path)
    assert text.splitlines() == [f'{labels[0]}、{separator}计算甲。', '答案：甲',
                                f'{labels[1]}、{separator}计算乙。', '答案：乙']
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [('计算甲。', '甲'), ('计算乙。', '乙')]


@pytest.mark.parametrize('start,template', [(0, '%1'), (21, '%1'), (1, '组2：%1'),
    (20, '组2：%1'), (21, '组2：%1'), (21, '固定标签'), (20, '第%1题')])
def test_uncuttable_circle_template_is_rejected(tmp_path, start, template):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle', text=template), start_override=start)
    for body in ('题甲。', '题乙。'):
        _number(doc.add_paragraph(body))
        doc.add_paragraph('答案：甲')
    with pytest.raises(BadRequestError, match='带圈.*模板'):
        _extract(doc, tmp_path)


def test_fallback_only_document_supports_explicit_question_shell(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle', text='第%1题'), start_override=21)
    for body in ('题甲。', '题乙。'):
        _number(doc.add_paragraph(body))
        doc.add_paragraph('答案：甲')
    assert [q.content for q in _heuristic_parse(_extract(doc, tmp_path))] == ['题甲。', '题乙。']


@pytest.mark.parametrize('template', ['组%1：%2', '%1'])
def test_child_referencing_fallback_parent_cannot_bypass_template_guard(tmp_path, template):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle') + _level(1, text=template), start_override=21)
    _number(doc.add_paragraph('子题。'), level=1)
    with pytest.raises(BadRequestError, match='带圈.*模板'):
        _extract(doc, tmp_path)


def test_child_with_visible_question_prefix_keeps_parent_fallback(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle') + _level(1, text='%2.（组%1）'), start_override=21)
    for body in ('计算甲。', '计算乙。'):
        _number(doc.add_paragraph(body), level=1)
        doc.add_paragraph('答案：甲')
    questions = _heuristic_parse(_extract(doc, tmp_path))
    assert [q.content for q in questions] == ['（组21） 计算甲。', '（组21） 计算乙。']


@pytest.mark.parametrize('legal', [False, True])
@pytest.mark.parametrize('template,accepted', [('%1', False), ('%2.（组%1）', True)])
def test_legal_child_still_validates_original_circle_reference(tmp_path, legal, template, accepted):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle') +
                _level(1, text=template, extra='<w:isLgl/>' if legal else ''), start_override=21)
    for body in ('计算甲。', '计算乙。'):
        _number(doc.add_paragraph(body), level=1)
        doc.add_paragraph('答案：甲')
    if not accepted:
        with pytest.raises(BadRequestError, match='带圈.*模板'):
            _extract(doc, tmp_path)
    else:
        assert [q.content for q in _heuristic_parse(_extract(doc, tmp_path))] == [
            '（组21） 计算甲。', '（组21） 计算乙。']


def test_linked_circle_fallback_restarts_options(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle') + _level(1, 'upperLetter', '%2.'), start_override=20)
    _style(doc, 'CircleFallback', 42)
    _linked(doc, style_id='CircleFallback')
    for body in ('选择甲。', '选择乙。'):
        _number(doc.add_paragraph(body), num_id=43)
        for option in ('甲', '乙'):
            _number(doc.add_paragraph(option), num_id=43, level=1)
        doc.add_paragraph('答案：A')
    questions = _heuristic_parse(_extract(doc, tmp_path))
    assert [q.content for q in questions] == ['选择甲。', '选择乙。']
    assert [q.options for q in questions] == [['A. 甲', 'B. 乙']] * 2


async def test_circle_fallback_survives_persistent_import(smart_doc_env, monkeypatch):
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
    _definition(doc, _level(fmt='decimalEnclosedCircle', text='%1、'), start_override=20)
    expected = [('计算甲。', '甲', '保留①和21。'), ('计算乙。', '乙', '保留⑳和22。')]
    for content, answer, explanation in expected:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
        doc.add_paragraph('解析：' + explanation)
    source = BytesIO()
    doc.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='circle-fallback.docx', file=source), _owner())).data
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
