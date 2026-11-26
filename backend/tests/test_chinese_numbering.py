"""中文自动题号的百位回退和公共切题边界。"""
import pytest
from docx import Document

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, question_blocks, split_for_chunks
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_smart_doc_commit_integrity import smart_doc_env


@pytest.mark.parametrize('value,label', [(0, '○'), (1, '一'), (9, '九'), (10, '十'),
    (11, '十一'), (19, '十九'), (20, '二十'), (21, '二十一'), (99, '九十九'),
    (100, '一○○'), (101, '一○一'), (110, '一一○'), (999, '九九九')])
def test_chinese_labels_preserve_literals(tmp_path, value, label):
    doc = Document()
    _definition(doc, _level(fmt='chineseCounting', text='第%1题（组2）'), start_override=value)
    _number(doc.add_paragraph('原文100与一百。'))
    assert _extract(doc, tmp_path) == f'第{label}题（组2） 原文100与一百。'


@pytest.mark.parametrize('template', ['%1', '组2：%1', '固定标签'])
def test_unrecognizable_chinese_templates_reject_before_merging(tmp_path, template):
    doc = Document()
    _definition(doc, _level(fmt='chineseCounting', text=template))
    for body in ('题甲。', '题乙。'):
        _number(doc.add_paragraph(body))
        doc.add_paragraph('答案：甲')
    with pytest.raises(BadRequestError, match='中文.*模板'):
        _extract(doc, tmp_path)


def test_unrecognizable_template_referencing_chinese_parent_rejects(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt='chineseCounting', text='%1、') + _level(1, text='组%1：%2'))
    for body in ('计算甲。', '计算乙。'):
        _number(doc.add_paragraph(body), level=1)
        doc.add_paragraph('答案：甲')
    with pytest.raises(BadRequestError, match='中文.*模板'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('value', [-1, 10000])
def test_chinese_unverified_range_is_rejected(tmp_path, value):
    doc = Document()
    _definition(doc, _level(fmt='chineseCounting'), start_override=value)
    _number(doc.add_paragraph('正文'))
    with pytest.raises(BadRequestError, match='编号格式 chineseCounting'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('template', ['%1、', '%1.', '%1．', '%1)', '%1）', '第%1题'])
@pytest.mark.parametrize('suffix,sep', [('space', ' '), ('tab', '\t'), ('nothing', '')])
def test_chinese_hundred_transition_reaches_shared_boundaries(tmp_path, template, suffix, sep):
    doc = Document()
    level = _level(fmt='chineseCounting', text=template).replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=99)
    for content, answer in [('计算100。', '甲'), ('计算一百。', '乙')]:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
    text = _extract(doc, tmp_path)
    assert text.splitlines()[0] == template.replace('%1', '九十九') + sep + '计算100。'
    assert text.splitlines()[2] == template.replace('%1', '一○○') + sep + '计算一百。'
    assert expected_questions(text) == len(split_for_chunks(text)) == len(question_blocks(text)) == 2
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [('计算100。', '甲'), ('计算一百。', '乙')]


@pytest.mark.parametrize('section', ['答案：', '解析：'])
def test_chinese_steps_stay_in_plain_question(section):
    text = '1. 写过程。\n' + section + '\n一、整理。\n二、计算。\n2. 写结果。\n答案：乙'
    first, second = _heuristic_parse(text)
    assert '一、整理。\n二、计算。' in (first.answer if section == '答案：' else first.explanation)
    assert second.answer == '乙'


@pytest.mark.parametrize('parser', [question_blocks, split_for_chunks, expected_questions, _heuristic_parse])
@pytest.mark.parametrize('text', ['一、题甲。\n二、题乙。', '一、题甲。\n答案：甲\n1. 题乙。',
    '1. 题干。\n一、子项。\n答案：甲'])
def test_ambiguous_chinese_boundaries_raise(parser, text):
    with pytest.raises(BadRequestError, match='中文.*歧义'):
        parser(text)


def test_chinese_heading_and_known_mixed_numbering():
    text = '一、单选题\n一、选择甲。\n答案：甲\n1. 选择乙。\n答案：乙'
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [('选择甲。', '甲'), ('选择乙。', '乙')]


def test_chinese_heading_does_not_erase_unnumbered_question():
    text = '一、单选题\n\n请选择正确结果？\nA. 甲\nB. 乙\n答案：A'
    question, = _heuristic_parse(text)
    assert question.content == '请选择正确结果？'
    assert question.options == ['A. 甲', 'B. 乙']
    assert question.answer == 'A'
    assert expected_questions(text) == 0


@pytest.mark.parametrize('heading', ['一、单选题 （共20分）', '一、选择题（每小题只有一个正确答案）'])
def test_question_type_heading_with_spacing_and_instructions(heading):
    text = heading + '\n1. 请选择正确结果？\nA. 甲\nB. 乙\n答案：A'
    question, = _heuristic_parse(text)
    assert question.content == '请选择正确结果？'
    assert question.answer == 'A'
    assert expected_questions(text) == 1


def test_question_starting_with_question_type_is_not_a_heading():
    text = '一、判断题中的命题都是真命题吗？\n答案：不是\n二、计算结果。\n答案：乙'
    assert expected_questions(text) == 2
    # 既有判断题校验会把非标准答案保留到题干，不能为新增切题规则丢掉它。
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [
        ('判断题中的命题都是真命题吗？\n【答案】不是', ''), ('计算结果。', '乙')]


@pytest.mark.parametrize('opening,closing', [('“', '”'), ('$$', '$$')])
def test_chinese_numbers_in_multiline_literal_remain_content(opening, closing):
    content = f'抄写。\n{opening}\n二、原文。\n答案：原文\n{closing}'
    text = '一、' + content + '\n答案：甲\n二、题乙。\n答案：乙'
    first, second = _heuristic_parse(text)
    assert (first.content, first.answer, second.answer) == (content, '甲', '乙')


def test_explicit_source_keeps_chinese_steps_and_headings():
    text = '【题目1】题甲。\n答案：甲\n解析：\n一、单选题\n二、步骤。\n答案：重复\n【题目2】题乙。\n答案：乙'
    first, second = question_blocks(text)
    assert '一、单选题\n二、步骤。\n答案：重复' in first
    assert second.startswith('【题目2】')


async def test_chinese_numbering_persistent_import(smart_doc_env, monkeypatch):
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
    _definition(doc, _level(fmt='chineseCounting', text='%1、'), start_override=99)
    expected = [('计算100。', '甲', '保留一百。'), ('计算一百。', '乙', '保留100。')]
    for content, answer, explanation in expected:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
        doc.add_paragraph('解析：' + explanation)
    source = BytesIO()
    doc.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='chinese.docx', file=source), _owner())).data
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
