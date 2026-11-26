"""四位题号不能合题，数字内容和显式Q题号不能截断。"""
import pytest
from docx import Document

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, question_blocks, split_for_chunks
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_smart_doc_commit_integrity import smart_doc_env


@pytest.mark.parametrize('first,second', [('999.', '1000.'), ('1000、', '1001、'),
    ('9998)', '9999)'), ('１０００．', '１００１．'), ('Q999', 'Q1000'),
    ('Q1000.', 'Q1001.'), ('Q１０００．', 'Q１００１．'), ('第999题', '第1000题'), ('第１０００题', '第１００１题')])
def test_four_digit_numbers_reach_all_consumers(first, second):
    text = first + ' 计算甲。\n答案：甲\n解析：保留1000。\n' + second + ' 计算乙。\n答案：乙'
    assert expected_questions(text) == len(question_blocks(text)) == len(split_for_chunks(text)) == 2
    a, b = _heuristic_parse(text)
    assert (a.content, a.answer, a.explanation) == ('计算甲。', '甲', '保留1000。')
    assert (b.content, b.answer) == ('计算乙。', '乙')


@pytest.mark.parametrize('prefix', ['Q1000', 'Q9999.', '第1000题'])
def test_explicit_four_digit_number_can_have_unknown_answer(prefix):
    question, = _heuristic_parse(prefix + ' 求结果。')
    assert (question.content, question.answer) == ('求结果。', '')
    assert expected_questions(prefix + ' 求结果。') == 1


@pytest.mark.parametrize('text', ['1000. 求甲。', '999. 求甲。\n1000. 条件乙。\n答案：乙',
    '999. 求甲。\n答案：甲\n1000. 求乙。'])
@pytest.mark.parametrize('parser', [question_blocks, split_for_chunks, expected_questions, _heuristic_parse])
def test_ambiguous_four_digit_numbers_are_explicitly_rejected(text, parser):
    with pytest.raises(BadRequestError, match='四位.*歧义'):
        parser(text)


@pytest.mark.parametrize('value', ['2026.10.27', '1000.5千克', '１０００．５千克'])
def test_four_digit_dates_and_decimal_values_remain_in_body(value):
    text = '1. 阅读记录。\n' + value + '\n答案：甲\n1000. 求结果。\n答案：乙'
    a, b = _heuristic_parse(text)
    assert a.content == '阅读记录。\n' + value
    assert b.content == '求结果。'
    assert expected_questions(text) == 2


@pytest.mark.parametrize('opening,closing', [('“', '”'), ('$$', '$$')])
def test_four_digit_prefixes_in_literals_are_not_questions(opening, closing):
    body = f'阅读原文。\n{opening}\n1000. 原文。\n答案：引用\n{closing}'
    text = '999. ' + body + '\n答案：甲\n1000. 求结果。\n答案：乙'
    first, second = _heuristic_parse(text)
    assert (first.content, first.answer, second.answer) == (body, '甲', '乙')


def test_four_digit_numeric_substep_keeps_established_family():
    text = '1000. 写过程。\n答案：甲\n解析：\n1) 开始。\n1000) 末步。\n1001. 求结果。\n答案：乙'
    first, second = _heuristic_parse(text)
    assert first.explanation == '1) 开始。\n1000) 末步。'
    assert second.content == '求结果。'


def test_explicit_sources_keep_four_digit_steps_in_place():
    text = '【题目1】写过程。\n答案：甲\n解析：\n1000. 末步。\n答案：重复\n【题目2】求结果。\n答案：乙'
    first, second = question_blocks(text)
    assert '1000. 末步。\n答案：重复' in first
    assert second.startswith('【题目2】')


def test_five_digit_q_is_not_partially_stripped():
    text = 'Q10000 是原始标识。\n答案：甲'
    question, = _heuristic_parse(text)
    assert question.content == 'Q10000 是原始标识。'
    assert expected_questions(text) == 0


@pytest.mark.parametrize('fmt', ['decimal', 'decimalFullWidth'])
@pytest.mark.parametrize('suffix', ['space', 'tab', 'nothing'])
def test_word_four_digit_transition_keeps_both_questions(tmp_path, fmt, suffix):
    doc = Document()
    level = _level(fmt=fmt).replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=999)
    for body in ('计算甲。', '计算乙。'):
        _number(doc.add_paragraph(body))
        doc.add_paragraph('答案：甲')
    assert [q.content for q in _heuristic_parse(_extract(doc, tmp_path))] == ['计算甲。', '计算乙。']


@pytest.mark.parametrize('fmt', ['decimal', 'decimalFullWidth'])
def test_word_number_touching_numeric_body_is_not_silently_merged(tmp_path, fmt):
    doc = Document()
    level = _level(fmt=fmt).replace('w:val="space"', 'w:val="nothing"')
    _definition(doc, level, start_override=999)
    _number(doc.add_paragraph('计算甲。'))
    doc.add_paragraph('答案：甲')
    _number(doc.add_paragraph('5+3等于多少？'))
    doc.add_paragraph('答案：8')
    with pytest.raises(BadRequestError, match='四位.*间隔'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('fmt', ['decimal', 'decimalFullWidth'])
@pytest.mark.parametrize('start', [999, 1000])
def test_word_q_number_cannot_consume_first_body_digit(tmp_path, fmt, start):
    doc = Document()
    level = _level(fmt=fmt, text='Q%1').replace('w:val="space"', 'w:val="nothing"')
    _definition(doc, level, start_override=start)
    _number(doc.add_paragraph('5+3等于多少？'))
    doc.add_paragraph('答案：8')
    with pytest.raises(BadRequestError, match='自动题号.*间隔'):
        _extract(doc, tmp_path)


async def test_four_digit_word_persistent_import(smart_doc_env, monkeypatch):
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
    _definition(doc, _level(), start_override=999)
    expected = [('计算甲。', '甲', '保留2026.10.27。'), ('计算乙。', '乙', '保留1000.5。')]
    for content, answer, explanation in expected:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
        doc.add_paragraph('解析：' + explanation)
    source = BytesIO()
    doc.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='four-digit.docx', file=source), _owner())).data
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
