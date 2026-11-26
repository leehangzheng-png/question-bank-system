"""含百千单位的中文编号应保持正文与题目边界，并拒绝不明确的来源。"""
import pytest
from docx import Document

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, question_blocks, split_for_chunks
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style
from tests.test_smart_doc_commit_integrity import smart_doc_env


@pytest.mark.parametrize('start,label', [
    (0, '〇'), (1, '一'), (9, '九'), (10, '十'), (11, '十一'), (19, '十九'),
    (20, '二十'), (21, '二十一'), (99, '九十九'), (100, '一百'), (101, '一百〇一'),
    (110, '一百一十'), (111, '一百一十一'), (199, '一百九十九'), (200, '二百'),
    (999, '九百九十九'), (1000, '一千'), (1001, '一千〇一'), (1010, '一千〇一十'),
    (1011, '一千〇一十一'), (1100, '一千一百'), (1101, '一千一百〇一'),
    (1110, '一千一百一十'), (1203, '一千二百〇三'), (2000, '二千'),
    (2010, '二千〇一十'), (9999, '九千九百九十九')])
def test_chinese_thousand_label_preserves_literal_body(tmp_path, start, label):
    doc = Document()
    _definition(doc, _level(fmt='chineseCountingThousand', text='第%1题（组2）'), start_override=start)
    _number(doc.add_paragraph('正文一千、1000与○。'))
    assert _extract(doc, tmp_path) == f'第{label}题（组2） 正文一千、1000与○。'


@pytest.mark.parametrize('start,first,second', [(99, '九十九', '一百'), (999, '九百九十九', '一千')])
@pytest.mark.parametrize('template', ['%1、', '%1.', '%1．', '%1)', '%1）', '第%1题'])
@pytest.mark.parametrize('suffix,separator', [('space', ' '), ('tab', '\t'), ('nothing', '')])
def test_chinese_thousand_transition_reaches_all_consumers(tmp_path, template, suffix, separator, start, first, second):
    doc = Document()
    level = _level(fmt='chineseCountingThousand', text=template).replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=start)
    for content, answer in [('计算甲。', '甲'), ('计算乙。', '乙')]:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
    text = _extract(doc, tmp_path)
    assert text.splitlines() == [template.replace('%1', first) + separator + '计算甲。', '答案：甲',
                                template.replace('%1', second) + separator + '计算乙。', '答案：乙']
    assert expected_questions(text) == len(question_blocks(text)) == len(split_for_chunks(text)) == 2
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [('计算甲。', '甲'), ('计算乙。', '乙')]


@pytest.mark.parametrize('parser', [question_blocks, split_for_chunks, expected_questions, _heuristic_parse])
@pytest.mark.parametrize('text', ['一千、求结果。', '第一千题求结果。',
    '1. 题干。\n一千、子项。\n答案：甲'])
def test_chinese_thousand_ambiguous_source_rejects(parser, text):
    with pytest.raises(BadRequestError, match='中文.*歧义'):
        parser(text)


@pytest.mark.parametrize('value', ['二千〇二十六.10.27', '一千.5千克', '一千．５千克'])
def test_chinese_thousand_numeric_content_stays_in_question(value):
    text = '一千、阅读记录。\n' + value + '\n答案：甲\n一千〇一、求结果。\n答案：乙'
    a, b = _heuristic_parse(text)
    assert (a.content, a.answer, b.content) == ('阅读记录。\n' + value, '甲', '求结果。')
    assert expected_questions(text) == 2


@pytest.mark.parametrize('opening,closing', [('“', '”'), ('$$', '$$')])
def test_chinese_thousand_inside_literal_remains_source(opening, closing):
    content = f'抄写。\n{opening}\n一千、原文。\n答案：引用\n{closing}'
    text = '一千、' + content + '\n答案：甲\n一千〇一、求结果。\n答案：乙'
    a, b = _heuristic_parse(text)
    assert (a.content, a.answer, b.answer) == (content, '甲', '乙')


def test_established_chinese_steps_remain_in_explanation():
    text = '1. 写过程。\n答案：甲\n解析：\n一、开始。\n一千、末步。\n2. 求结果。\n答案：乙'
    a, b = _heuristic_parse(text)
    assert a.explanation == '一、开始。\n一千、末步。'
    assert b.content == '求结果。'


def test_explicit_source_keeps_chinese_thousand_steps():
    text = '【题目1】写过程。\n答案：甲\n解析：\n一千、末步。\n答案：引用\n【题目2】求结果。\n答案：乙'
    a, b = question_blocks(text)
    assert '一千、末步。\n答案：引用' in a
    assert b.startswith('【题目2】')


@pytest.mark.parametrize('template', ['%1', '组%1：', '固定标签'])
def test_chinese_thousand_uncuttable_template_rejects(tmp_path, template):
    doc = Document()
    _definition(doc, _level(fmt='chineseCountingThousand', text=template), start_override=1000)
    _number(doc.add_paragraph('正文。'))
    with pytest.raises(BadRequestError, match='中文.*模板'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('legal', [False, True])
@pytest.mark.parametrize('start', [-1, 10000])
def test_legal_cannot_bypass_chinese_parent_range(tmp_path, legal, start):
    doc = Document()
    _definition(doc, _level(fmt='chineseCountingThousand') + _level(1, text='%2.（组%1）',
        extra='<w:isLgl/>' if legal else ''), start_override=start)
    _number(doc.add_paragraph('计算甲。'), level=1)
    with pytest.raises(BadRequestError, match='编号格式 chineseCountingThousand'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('legal,parent', [(False, '一千'), (True, '1000')])
@pytest.mark.parametrize('template,accepted', [('%2.（组%1）', True), ('%1', False)])
def test_chinese_thousand_parent_reference_keeps_origin_guard(tmp_path, legal, parent, template, accepted):
    doc = Document()
    _definition(doc, _level(fmt='chineseCountingThousand') + _level(1, text=template,
        extra='<w:isLgl/>' if legal else ''), start_override=1000)
    _number(doc.add_paragraph('计算甲。'), level=1)
    doc.add_paragraph('答案：甲')
    if accepted:
        question, = _heuristic_parse(_extract(doc, tmp_path))
        assert (question.content, question.answer) == (f'（组{parent}） 计算甲。', '甲')
    else:
        with pytest.raises(BadRequestError, match='中文.*模板'):
            _extract(doc, tmp_path)


@pytest.mark.parametrize('separator', ['.', '．'])
def test_chinese_word_label_touching_numeric_body_rejects(tmp_path, separator):
    doc = Document()
    level = _level(fmt='chineseCountingThousand', text='%1' + separator).replace('w:val="space"', 'w:val="nothing"')
    _definition(doc, level, start_override=1000)
    _number(doc.add_paragraph('5+3是多少？'))
    doc.add_paragraph('答案：8')
    with pytest.raises(BadRequestError, match='间隔'):
        _extract(doc, tmp_path)


def test_chinese_thousand_linked_list_restarts_options(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt='chineseCountingThousand', text='%1、') + _level(1, 'upperLetter', '%2.'), start_override=999)
    _style(doc, 'ChineseThousand', 42)
    _linked(doc, style_id='ChineseThousand')
    for content in ('选择甲。', '选择乙。'):
        _number(doc.add_paragraph(content), num_id=43)
        for option in ('甲', '乙'):
            _number(doc.add_paragraph(option), num_id=43, level=1)
        doc.add_paragraph('答案：A')
    assert [(q.content, q.options) for q in _heuristic_parse(_extract(doc, tmp_path))] == [
        ('选择甲。', ['A. 甲', 'B. 乙']), ('选择乙。', ['A. 甲', 'B. 乙'])]


def test_five_digit_chinese_text_is_not_partially_stripped():
    question, = _heuristic_parse('第一万题是原始标识。\n答案：甲')
    assert question.content == '第一万题是原始标识。'


async def test_chinese_thousand_persistent_import(smart_doc_env, monkeypatch):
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
    _definition(doc, _level(fmt='chineseCountingThousand', text='%1、'), start_override=999)
    expected = [('计算甲。', '甲', '保留一千与○。'), ('计算乙。', '乙', '保留2026.10.27。')]
    for content, answer, explanation in expected:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
        doc.add_paragraph('解析：' + explanation)
    source = BytesIO()
    doc.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='four-digit-chinese.docx', file=source), _owner())).data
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


@pytest.mark.parametrize('label', ['一百零一', '一百〇一', '一千零一十', '一千〇一十', '零', '〇'])
def test_chinese_unit_raw_zero_variants(label):
    question, = _heuristic_parse(label + '、保留零、〇与○。\n答案：甲')
    assert (question.content, question.answer) == ('保留零、〇与○。', '甲')


@pytest.mark.parametrize('label', ['一千百', '一百零零一', '一百一', '一万', '百一'])
def test_noncanonical_unit_number_keeps_source(label):
    content = label + '、原始标识。'
    question, = _heuristic_parse(content + '\n答案：甲')
    assert question.content == content


@pytest.mark.parametrize('heading', ['一百、单选题', '一千〇一．选择题（共20分）'])
def test_unit_number_type_heading(heading):
    text = heading + '\n一百、选择甲。\nA. 甲\nB. 乙\n答案：A'
    question, = _heuristic_parse(text)
    assert (question.content, question.answer) == ('选择甲。', 'A')
    assert expected_questions(text) == 1


def test_unit_number_real_question_starting_with_type():
    question, = _heuristic_parse('一百、判断题的定义是什么？\n答案：正确')
    assert question.content == '判断题的定义是什么？'


@pytest.mark.parametrize('start', [-1, 10000])
def test_unit_number_direct_range(tmp_path, start):
    doc = Document()
    _definition(doc, _level(fmt='chineseCountingThousand'), start_override=start)
    _number(doc.add_paragraph('正文。'))
    with pytest.raises(BadRequestError, match='编号格式 chineseCountingThousand'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('start,heading', [(100, '单选题'), (1001, '选择题（共20分）')])
@pytest.mark.parametrize('dot', ['.', '．'])
@pytest.mark.parametrize('suffix', ['space', 'tab', 'nothing'])
def test_word_unit_heading_keeps_question(tmp_path, start, heading, dot, suffix):
    doc = Document()
    level = _level(fmt='chineseCountingThousand', text='%1' + dot).replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=start)
    _number(doc.add_paragraph(heading))
    _number(doc.add_paragraph('选择甲。'))
    doc.add_paragraph('A. 甲\nB. 乙\n答案：A')
    text = _extract(doc, tmp_path)
    question, = _heuristic_parse(text)
    assert (question.content, question.answer) == ('选择甲。', 'A')
    assert expected_questions(text) == 1


@pytest.mark.parametrize('dot', ['.', '．'])
@pytest.mark.parametrize('suffix', ['space', 'tab'])
@pytest.mark.parametrize('body', ['5+3是多少？', '５+3是多少？'])
def test_word_unit_numeric_body_with_gap(tmp_path, dot, suffix, body):
    doc = Document()
    level = _level(fmt='chineseCountingThousand', text='%1' + dot).replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=100)
    _number(doc.add_paragraph(body))
    doc.add_paragraph('答案：8')
    question, = _heuristic_parse(_extract(doc, tmp_path))
    assert (question.content, question.answer) == (body, '8')
