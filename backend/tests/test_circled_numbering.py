"""带圈编号可导入，歧义必须在切题/分块/统计的共同入口明确暴露。"""
import pytest
from docx import Document

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, split_for_chunks, question_blocks
from app.services.smart_parse_service import _heuristic_parse
from tests.test_document_numbering import _definition, _extract, _level, _number
from tests.test_word_numbering_style_links import _linked, _style
from tests.test_smart_doc_commit_integrity import smart_doc_env


@pytest.mark.parametrize('start,label', [(1, '①'), (9, '⑨'), (10, '⑩'), (19, '⑲'), (20, '⑳')])
def test_circled_label_preserves_literal_template_and_body(tmp_path, start, label):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle', text='%1.（组2）'), start_override=start)
    _number(doc.add_paragraph('正文①与2。'))
    assert _extract(doc, tmp_path) == f'{label}.（组2） 正文①与2。'


@pytest.mark.parametrize('start', [-1, 10000, 10001])
def test_unverified_circle_range_is_explicitly_rejected(tmp_path, start):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle', text='%1'), start_override=start)
    _number(doc.add_paragraph('正文'))
    with pytest.raises(BadRequestError, match='编号格式 decimalEnclosedCircle'):
        _extract(doc, tmp_path)


@pytest.mark.parametrize('suffix,separator', [('space', ' '), ('tab', '\t'), ('nothing', '')])
def test_circled_docx_reaches_shared_splitter(tmp_path, suffix, separator):
    doc = Document()
    level = _level(fmt='decimalEnclosedCircle', text='%1').replace('w:val="space"', f'w:val="{suffix}"')
    _definition(doc, level, start_override=19)
    for content, answer in [('计算１+2。', '3'), ('求３+4。', '7')]:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
    text = _extract(doc, tmp_path)
    assert text.splitlines() == [f'⑲{separator}计算１+2。', '答案：3', f'⑳{separator}求３+4。', '答案：7']
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [('计算１+2。', '3'), ('求３+4。', '7')]


def test_circled_linked_questions_restart_option_letters(tmp_path):
    doc = Document()
    _definition(doc, _level(fmt='decimalEnclosedCircle', text='%1') + _level(1, 'upperLetter', '%2.'))
    _style(doc, 'CircleNumbers', 42)
    _linked(doc, style_id='CircleNumbers')
    for content in ('选择甲。', '选择乙。'):
        _number(doc.add_paragraph(content), num_id=43)
        for option in ('甲', '乙'):
            _number(doc.add_paragraph(option), num_id=43, level=1)
        doc.add_paragraph('答案：A')
    questions = _heuristic_parse(_extract(doc, tmp_path))
    assert [q.content for q in questions] == ['选择甲。', '选择乙。']
    assert [q.options for q in questions] == [['A. 甲', 'B. 乙']] * 2


@pytest.mark.parametrize('punctuation', ['', '.', '．', '、', ')', '）'])
def test_text_circle_prefixes_with_own_answers(punctuation):
    text = f'①{punctuation}计算甲。\n答案：甲\n解析：说明①和②。\n②{punctuation}计算乙。\n答案：乙'
    assert expected_questions(text) == len(split_for_chunks(text)) == len(question_blocks(text)) == 2
    first, second = _heuristic_parse(text)
    assert (first.content, first.answer, first.explanation) == ('计算甲。', '甲', '说明①和②。')
    assert (second.content, second.answer) == ('计算乙。', '乙')


@pytest.mark.parametrize('section', ['答案：', '解析：'])
def test_circle_steps_stay_in_normal_numbered_solution(section):
    text = '1. 写出过程。\n' + section + '\n①先整理。\n②再计算。\n2. 写出结果。\n答案：乙'
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    first, second = _heuristic_parse(text)
    field = first.answer if section == '答案：' else first.explanation
    assert '①先整理。\n②再计算。' in field
    assert second.content == '写出结果。'


def test_interleaved_circle_steps_do_not_reset_numeric_subanswer_family():
    text = ('1. 写出过程。\n答案：\n1) 第一部分。\n①先整理。\n②再计算。\n'
            '2) 第二部分。\n2. 写出结果。\n答案：乙')
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    first, second = _heuristic_parse(text)
    assert first.answer == '1) 第一部分。\n①先整理。\n②再计算。\n2) 第二部分。'
    assert second.answer == '乙'


@pytest.mark.parametrize('ordinary', ['1.', '1)', '1、'])
def test_circled_question_then_restarted_plain_question_keeps_both(ordinary):
    text = '①写出甲。\n答案：甲\n' + ordinary + ' 写出乙。\n答案：乙'
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [('写出甲。', '甲'), ('写出乙。', '乙')]


@pytest.mark.parametrize('ordinary', ['1.', '1)', '2、'])
def test_unknown_plain_question_after_circle_is_not_merged(ordinary):
    text = '①写出甲。\n答案：甲\n' + ordinary + ' 写出乙。'
    with pytest.raises(BadRequestError, match='带圈.*歧义'):
        _heuristic_parse(text)


@pytest.mark.parametrize('opening,closing', [('“', '”'), ('$$', '$$')])
def test_multiline_literal_answer_cannot_start_parent_solution(opening, closing):
    text = f'1. 读下列字符串。\n{opening}\n答案：甲\n{closing}\n①条件甲。\n答案：乙'
    with pytest.raises(BadRequestError, match='带圈.*歧义'):
        _heuristic_parse(text)


@pytest.mark.parametrize('opening,closing', [('“', '”'), ('$$', '$$')])
def test_circle_and_answer_inside_multiline_literal_stay_in_explanation(opening, closing):
    text = f'1. 题甲。\n答案：甲\n解析：\n{opening}\n①条件甲。\n答案：乙\n{closing}'
    question, = _heuristic_parse(text)
    assert expected_questions(text) == 1
    assert question.answer == '甲'
    assert question.explanation == f'{opening}\n①条件甲。\n答案：乙\n{closing}'


@pytest.mark.parametrize('opening,closing', [('“', '”'), ('$$', '$$')])
def test_literal_circle_without_real_numbering_keeps_complete_unstructured_text(opening, closing):
    text = f'请抄写原文。\n{opening}\n①条件甲。\n答案：乙\n{closing}'
    question, = _heuristic_parse(text)
    assert question.content == text
    assert question.answer == ''
    assert expected_questions(text) == 0


@pytest.mark.parametrize('opening,closing', [('“', '”'), ('$$', '$$')])
def test_real_circle_question_can_contain_literal_circle_before_its_answer(opening, closing):
    body = f'请抄写原文。\n{opening}\n②字符串。\n答案：引用内\n{closing}'
    text = '①' + body + '\n答案：真实答案'
    question, = _heuristic_parse(text)
    assert question.content == body
    assert question.answer == '真实答案'
    assert expected_questions(text) == 1


@pytest.mark.parametrize('marker', ['【 题目{} 】', '【题目 {}】'])
def test_spaced_source_markers_keep_circle_and_repeated_answer_in_original_block(marker):
    text = marker.format(1)+'题甲。\n答案：甲\n解析：\n①条件甲。\n答案：乙\n'+marker.format(2)+'题乙。\n答案：丙'
    blocks = question_blocks(text)
    assert len(blocks) == expected_questions(text) == 2
    assert '①条件甲。\n答案：乙' in blocks[0]
    assert '题乙。' in blocks[1]


@pytest.mark.parametrize('text', [
    '①第一题。\n②第二题。',
    '①第一题。\n答案：甲\n解析：\n①先整理。\n②再计算。',
    '1. 判断下列两项。\n①条件甲。\n②条件乙。\n答案：甲',
    '1. 普通题。\n答案：甲\n②另一题没有答案。',
    '①题干中的字符串。\n“答案：甲”\n②另一个字符串。\n“答案：乙”',
])
@pytest.mark.parametrize('parser', [question_blocks, split_for_chunks, expected_questions, _heuristic_parse])
def test_ambiguous_circled_boundaries_are_not_silently_accepted(text, parser):
    with pytest.raises(BadRequestError, match='带圈.*歧义'):
        parser(text)


def test_explicit_source_markers_keep_circle_steps_in_their_original_field():
    text = '【题目1】写出过程。\n答案：甲\n解析：\n①整理。\n②计算。\n【题目2】写出结果。\n答案：乙'
    assert expected_questions(text) == 2
    first, second = _heuristic_parse(text)
    assert '①整理。\n②计算。' in first.explanation
    assert second.content == '写出结果。'


def test_solution_circled_run_continues_without_own_answer():
    """语料形态：【例N】解析里 ① 写在"解："之后，②③④⑤ 各占一行。"""
    text = ('【例1】下列说法：①整数包括正整数和负整数；②分数包括正分数和负分数．\n'
            '【答案】C\n【分析】根据有理数的分类方法逐一判断即可．\n'
            '【详解】解：①整数包括正整数、负整数和0，故原说法错误，不符合题意；\n'
            '②分数包括正分数和负分数，故原说法正确，符合题意；\n'
            '③-7既是负数也是整数，但不是自然数，故原说法正确，符合题意；\n'
            '④0既是正整数也是负整数，故原说法错误，不符合题意；\n'
            '⑤非负分数就是正分数，故原说法正确，符合题意．\n'
            '∴正确的个数是3个．')
    assert expected_questions(text) == len(split_for_chunks(text)) == len(question_blocks(text)) == 1
    question, = _heuristic_parse(text)
    assert '⑤非负分数就是正分数' in (question.explanation or '') + question.content


def test_stem_circled_subitems_with_later_answer_stay_one_question():
    """语料形态：题干里（1）①②③ 子问，答案在块末【答案】里统一给出。"""
    text = ('【变式9-2】（1）①用“<”“>”或“=”填空：|+6|-|+5|__$|(+6)-(+5)|$；\n'
            '②求10月1日至5日这五天游客总人数．\n'
            '③某景区统计结果．\n'
            '（2）若10月8日到该风景区的游客人数与9月30日的游客人数持平，那么“■”表示的数应是多少．\n'
            '【答案】(1)①3万，②17.4万人\n(2)$-1$')
    assert expected_questions(text) == len(split_for_chunks(text)) == len(question_blocks(text)) == 1
    question, = _heuristic_parse(text)
    assert question.answer


def test_mid_line_first_circle_counts_as_previous_value():
    """①出现在"解："之后时，行首 ② 仍是续行，不是新题。"""
    text = ('【例2】计算：$1+1$。\n【答案】2\n【详解】解：①先整理。\n②再计算。\n∴结果为2．\n')
    assert expected_questions(text) == len(split_for_chunks(text)) == 1
    assert '②再计算' in question_blocks(text)[0]


def test_non_monotone_circled_line_inside_solution_is_still_rejected():
    text = ('【例3】判断正误。\n【详解】解：①甲对；②乙对；③丙对；\n'
            '②后面没有答案的行。\n')
    with pytest.raises(BadRequestError, match='带圈.*歧义'):
        split_for_chunks(text)


def test_circled_skipped_value_still_rejected():
    """没有 ①② 前序的行首 ③ 不是续行：既不吸收，也不静默合并。"""
    text = '【例4】计算甲。\n③没有前序编号的行。\n答案：甲\n'
    with pytest.raises(BadRequestError, match='带圈.*歧义'):
        split_for_chunks(text)


def test_circled_restart_inside_solution_merges_and_keeps_every_line():
    """裁定：解析区内重新从 ① 开始的第二组枚举仍留在原题（语料"分类讨论"排版），
    但必须逐字保留，不得丢行。"""
    text = ('【例1】判断。\n【详解】解：①甲；\n②乙；\n①当 $x>0$ 时；\n②当 $x<0$ 时。\n')
    assert expected_questions(text) == len(split_for_chunks(text)) == 1
    block = question_blocks(text)[0]
    for marker in ('①甲', '②乙', '①当 $x>0$', '②当 $x<0$'):
        assert marker in block


def test_circled_as_question_scheme_unchanged():
    text = '①写出甲。\n答案：甲\n②写出乙。\n答案：乙'
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    assert [(q.content, q.answer) for q in _heuristic_parse(text)] == [
        ('写出甲。', '甲'), ('写出乙。', '乙')]


def test_knowledge_circle_list_is_not_a_question():
    text = '【知识点1】分类\n①定义甲\n②性质乙\n1. 计算结果。\n答案：甲'
    question, = _heuristic_parse(text)
    assert question.content == '计算结果。'
    assert expected_questions(text) == 1


async def test_circled_numbering_survives_draft_confirm_retry_and_detail(smart_doc_env, monkeypatch):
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
    _definition(doc, _level(fmt='decimalEnclosedCircle', text='%1'))
    expected = [('计算１+2。', '3', '保留①条件。'), ('求３+4。', '7', '保留②条件。')]
    for content, answer, explanation in expected:
        _number(doc.add_paragraph(content))
        doc.add_paragraph('答案：' + answer)
        doc.add_paragraph('解析：' + explanation)
    source = BytesIO()
    doc.save(source)
    source.seek(0)
    preview = (await api.smart_doc_import(UploadFile(filename='circled.docx', file=source), _owner())).data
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
