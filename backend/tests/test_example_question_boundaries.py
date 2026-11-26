"""Explicit example/variant labels own their numbered conditions and rules."""
import pytest
from app.services.question_blocks import expected_questions, question_blocks, split_for_chunks
from app.services.smart_parse_service import _heuristic_parse, smart_parse_service


@pytest.mark.parametrize('parent', ['【例1】', '【例题1】', '【变式9-3】', '【变式9—3】'])
def test_explicit_example_keeps_numbered_conditions_in_same_question(parent):
    source = parent + '''某商场抽奖，规则如下：
1．抽奖方案有以下两种：
方案A，摸到红球奖励15元。
方案B，摸到红球奖励10元。
2．抽奖条件是：
每满100元可抽奖一次。
(1)求所获奖金为15元的概率。
【答案】三分之一
【变式10-1】计算下一题。
【答案】甲'''
    assert expected_questions(source) == 2
    assert len(question_blocks(source)) == len(split_for_chunks(source)) == 2
    parsed = _heuristic_parse(smart_parse_service._clean_text(source))
    assert len(parsed) == 2
    assert '1.抽奖方案' in parsed[0].content
    assert '2.抽奖条件' in parsed[0].content
    assert '每满100元' in parsed[0].content
    assert parsed[1].content == '计算下一题。'


def test_example_label_inside_quoted_question_is_not_a_new_scheme():
    source = '1. 解释引文“\n【例1】这是引文。\n”含义。\n2. 计算乙。'
    assert expected_questions(source) == 2
    assert '【例1】' in question_blocks(source)[0]


def test_numbered_exercises_after_knowledge_heading_are_still_questions():
    source = '【例1】前一题。\n【答案】甲\n【知识点2】定义\n1. 计算乙。\n【答案】乙\n2. 计算丙。\n【答案】丙'
    assert expected_questions(source) == 3
    assert len(_heuristic_parse(source)) == 3


@pytest.mark.parametrize('second', ['Q2.', '第2题'])
def test_explicit_mixed_question_number_is_not_an_example_condition(second):
    source = f'【例1】计算甲。\n{second}计算乙。\n【答案】乙'
    assert expected_questions(source) == 2
    parsed = _heuristic_parse(source)
    assert len(parsed) == 2
    assert parsed[0].answer == ''
    assert parsed[1].answer == '乙'
