"""题干内的圈号枚举：①…④ 是子项而不是题号（P4 语料实测形态）。

三类证据都来自真实原件（工作日志/2026-11-12-P4圈号整改/fail_points.jsonl）：
A 一行内 ≥2 个升序圈号（一行只能是一个题号）；
B 圈号序列之后、本块答案标题之前还有题干正文（选项/图/设问）；
C 答案标题内容按圈号逐项回答（【答案】①③④）。
三条都要求「本块已有题号族且块内尚未出现答案标题」，避免把解析完之后的新题吞进上一题。
"""
import pytest

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, split_for_chunks, question_blocks
from app.services.smart_parse_service import _heuristic_parse


def test_inline_circled_conditions_stay_in_numbered_stem():
    text = ('7．数轴上A，B，C三点所代表的数分别是a、b、2．下列四个选项中，有（　　）\n'
            '①图甲　②图乙　③图丙　④图丁\n'
            'A．1个\tB．2个\tC．3个\tD．4个\n'
            '【答案】B\n'
            '【分析】逐步判断即可．\n'
            '8．下一题。\n'
            '【答案】C')
    assert expected_questions(text) == len(split_for_chunks(text)) == len(question_blocks(text)) == 2
    first, second = _heuristic_parse(text)
    assert '①图甲' in first.content and '④图丁' in first.content
    assert first.answer == 'B'
    assert second.content == '下一题。'


def test_circled_run_followed_by_options_stays_in_explicit_stem():
    text = ('【变式3-3】下列各数中，在0到1之间数的个数是（　　）\n'
            '①$-a-1$；\n'
            '②$|a+1|$；\n'
            '③$2-|a|$；\n'
            '④$\\frac{1}{2}|a|$．\n'
            '{{img:9}}\n'
            'A．1\tB．2\tC．3\tD．4\n'
            '【答案】D\n'
            '【分析】逐个判断即可．\n'
            '【变式3-4】另一题。\n'
            '【答案】A')
    assert expected_questions(text) == len(split_for_chunks(text)) == len(question_blocks(text)) == 2
    first, second = _heuristic_parse(text)
    assert '①$-a-1$' in first.content and '④' in first.content
    assert first.answer == 'D'
    assert second.content == '另一题。'


def test_answer_that_enumerates_circled_labels_keeps_run_in_one_question():
    text = ('【变式4-2】已知a、b为有理数，下列说法：\n'
            '①若a、b互为相反数，则甲；\n'
            '②若a+b＜0，则乙；\n'
            '③若|a﹣b|＝0，则丙；\n'
            '④若|a|＞|b|，则丁是负数．\n'
            '【答案】①③④\n'
            '【变式4-3】另一题。\n'
            '【答案】B')
    assert expected_questions(text) == len(split_for_chunks(text)) == len(question_blocks(text)) == 2
    first, second = _heuristic_parse(text)
    assert first.answer == '①③④'
    assert '④若|a|＞|b|' in first.content
    assert second.content == '另一题。'


def test_circled_numbering_still_works_as_question_scheme():
    text = '①写出甲。\nA．1\tB．2\n答案：B\n②写出乙。\n答案：甲'
    assert expected_questions(text) == len(split_for_chunks(text)) == 2
    first, second = _heuristic_parse(text)
    assert (first.content, first.answer) == ('写出甲。\nA．1\tB．2', 'B')
    assert (second.content, second.answer) == ('写出乙。', '甲')


def test_named_marker_stem_run_with_joint_answer_stays_one_question():
    """语料形态：【变式7-3】…①当输入x为0时…②已知x为负整数…，答案 18 -2 覆盖两项。"""
    text = ('【变式7-3】如图是一个运算程序流程图.\n'
            '①当输入数x为0时，输出数y是________.\n'
            '②已知输入数x为负整数，则输入数x最大值为________.\n'
            '【答案】18 -2\n'
            '【分析】①将x=0代入即可．\n'
            '【变式7-4】另一题。\n'
            '【答案】A')
    assert expected_questions(text) == len(split_for_chunks(text)) == len(question_blocks(text)) == 2
    first, second = _heuristic_parse(text)
    assert first.answer == '18 -2'
    assert '②已知输入数x为负整数' in first.content
    assert second.content == '另一题。'


@pytest.mark.parametrize('text', [
    '1. 判断下列两项。\n①条件甲。\n②条件乙。\n答案：甲',
])
def test_plain_number_family_still_refuses_without_evidence(text):
    """普通数字题号族里带圈仍可能是题号：没有证据就保持拒绝。"""
    with pytest.raises(BadRequestError, match='带圈.*歧义'):
        question_blocks(text)
