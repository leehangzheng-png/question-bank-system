"""Malformed source punctuation must not hide questions or split solutions."""
import pytest
from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions
from app.services.smart_parse_service import _heuristic_parse


@pytest.mark.parametrize('first', ['“数形结合"是一种方法。', '“黄金三角形“的性质如下。'])
def test_unclosed_quote_crossing_explicit_questions_is_rejected(first):
    source = '【例1】' + first + '\n【变式1-1】说明“和平数”的含义。'
    with pytest.raises(BadRequestError, match='引号'):
        _heuristic_parse(source)


def test_balanced_multiline_quote_keeps_quoted_question_marker_literal():
    source = '1. 解释引文“\n【例1】这里是引文。\n”含义。\n2. 计算乙。'
    assert expected_questions(source) == 2
    assert '【例1】' in _heuristic_parse(source)[0].content


def test_solution_number_matching_an_explicit_parent_subpart_is_not_a_question():
    source = '''37. 解下列方程：
(1)x+1=2
(2)x+2=3
(3)x+3=4
【答案】(1)1；(2)1；(3)1
【详解】解：(1)移项得到x=1。
(2)移项得到x=1。
3)移项得到x=1。
38. 计算乙。
【答案】乙'''
    parsed = _heuristic_parse(source)
    assert len(parsed) == expected_questions(source) == 2
    assert '3)移项得到x=1。' in parsed[0].explanation
    assert parsed[1].answer == '乙'


def test_different_style_question_with_own_answer_is_not_swallowed_as_subpart():
    source = '1. 求(3)的结果。\n(3)计算甲。\n【答案】甲\n3)计算乙。\n【答案】乙'
    parsed = _heuristic_parse(source)
    assert len(parsed) == 2
    assert [question.answer for question in parsed] == ['甲','乙']


def test_matched_typo_step_does_not_change_later_question_numbering_scheme():
    source = '1. 解题。\n(3)计算甲。\n(4)计算乙。\n【答案】甲\n【详解】\n3)本题第三步。\n4)独立题目。\n【答案】乙'
    parsed = _heuristic_parse(source)
    assert len(parsed) == 2
    assert parsed[1].answer == '乙'
