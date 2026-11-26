"""答案标题不识别、多行截断和解析污染题干/题型的回归。"""
from pathlib import Path
import pytest
from app.services.smart_parse_service import _heuristic_parse

SAMPLE = (Path(__file__).parent / 'fixtures/solution-answer.txt').read_text(encoding='utf-8')
ANSWER = r'''(1)$\frac{12}{5}$，$10$，$3.1415$，$0.6$，$7\frac{1}{2}$
(2)$-2\frac{1}{3}$，$-5$，$-\frac{11}{3}$
(3)$10$，$0$，$-5$'''


def test_full_solution_keeps_three_answers_and_moves_analysis_out_of_stem():
    q, = _heuristic_parse('【例1】把各数填入相应集合：\n' + SAMPLE)
    assert q.answer == ANSWER
    assert q.content == '把各数填入相应集合：'
    assert q.explanation.startswith('【分析】')
    assert '【详解】' in q.explanation and q.explanation.endswith('是解题关键.')
    assert q.type == 4 and q.uncertain is False


@pytest.mark.parametrize('heading', ['【答案】', '【 正确答案 】', '答案：', '正确答案:', 'Answer:'])
def test_answer_heading_preserves_multiline_subanswers(heading):
    q, = _heuristic_parse('1. 写出计算结果\n' + heading + '(1)甲\n(2)乙\n(3)丙\n【详解】逐项计算')
    assert q.answer == '(1)甲\n(2)乙\n(3)丙'
    assert q.content == '写出计算结果'
    assert q.explanation == '【详解】逐项计算'


def test_analysis_cannot_turn_an_unrelated_question_into_a_judgment_question():
    q, = _heuristic_parse('1. 请写出计算结果\n【答案】2\n【分析】先判断正负再计算\n【详解】1+1=2')
    assert q.type == 5
    assert q.answer == '2'
    assert q.content == '请写出计算结果'


def test_quoted_heading_inside_stem_is_not_a_section_boundary():
    text = '解释文中“【答案】”这个标签的含义，保留原文。'
    q, = _heuristic_parse('1. ' + text)
    assert q.content == text and q.answer == ''


def test_generic_explanation_heading_keeps_legacy_body_and_image_reference():
    q, = _heuristic_parse('1. 计算结果\n答案：甲\n解析：推导 $x^2$ {{img:0}}\n保留下一行')
    assert q.answer == '甲'
    assert q.explanation == '推导 $x^2$ {{img:0}}\n保留下一行'
    assert q.content == '计算结果'


def test_inline_bracket_sections_after_a_leading_answer_heading_are_separated():
    q, = _heuristic_parse('1. 选出偶数\nA. 1 B. 2\n【答案】B【分析】根据定义【详解】2为偶数【点睛】注意概念')
    assert q.answer == 'B' and q.options == ['A. 1', 'B. 2']
    assert q.content == '选出偶数'
    assert q.explanation == '【分析】根据定义\n【详解】2为偶数\n【点睛】注意概念'


def test_multiple_answer_headers_are_preserved_for_manual_review():
    body = '题干内容\n【答案】甲\n【答案】乙\n【详解】两个来源冲突'
    q, = _heuristic_parse('1. ' + body)
    assert q.content == body and q.answer == '' and q.uncertain is True


def test_legacy_inline_answer_still_works_before_a_separate_explanation():
    q, = _heuristic_parse('1. 选出偶数 A. 1 B. 2 答案：B\n解析：根据定义2为偶数')
    assert q.answer == 'B' and q.options == ['A. 1', 'B. 2']
    assert q.content == '选出偶数' and q.explanation == '根据定义2为偶数'


def test_invalid_multiline_judgment_answer_is_kept_for_manual_review():
    q, = _heuristic_parse('1. 判断下列说法是否正确，并说明理由\n答案：正确\n因为等式左右相等\n解析：说明过程')
    assert q.type == 3 and q.answer == '' and q.uncertain is True
    assert '正确\n因为等式左右相等' in q.content
    assert q.explanation == '说明过程'


@pytest.mark.parametrize('marker', ['[附图0]', '{{img:bad}}'])
def test_unrestored_or_invalid_image_answer_stays_in_source(marker):
    body = '写出图形答案\n【答案】见图 ' + marker + '\n【详解】原图解释'
    q, = _heuristic_parse('1. ' + body)
    assert q.content == body and q.answer == '' and q.uncertain is True


@pytest.mark.parametrize('literal', ['“【解析】”', '「【分析】」', '"【答案】"', '`【答案】`', '$\\text{【解析】}$'])
def test_quoted_section_name_inside_answer_is_literal_text(literal):
    q, = _heuristic_parse('1. 抄写字符串\n【答案】字符串为' + literal + '，请原样填写。\n【详解】按原文抄写')
    assert q.answer == '字符串为' + literal + '，请原样填写。'
    assert q.explanation == '【详解】按原文抄写'


@pytest.mark.parametrize('outer', ['1. ', '【例1】'])
def test_numbered_subanswers_remain_inside_their_question(outer):
    from app.services.question_blocks import expected_questions, split_for_chunks
    following = '2. ' if outer == '1. ' else '【变式1-1】'
    text = outer+'写出两组结果\n【答案】\n1) 甲\n2) 乙\n【详解】逐项计算\n'+following+'写出第三组结果\n【答案】丙\n【详解】直接计算'
    questions = _heuristic_parse(text)
    assert len(questions) == expected_questions(text) == len(split_for_chunks(text)) == 2
    assert questions[0].answer == '1) 甲\n2) 乙'
    assert questions[1].answer == '丙'


def test_image_answer_passes_the_native_word_fidelity_gate_in_its_own_field():
    from app.services.document_fidelity import prepare_document_preview
    from app.services.smart_parse_service import smart_parse_service
    source = '【例1】写出图形答案\n【答案】见图 {{img:0}}\n【详解】原图解释'
    doc = {'text':source,'image_count':1,'image_urls':['/uploads/smart_doc/fixture/img_0.png'],'extraction':{'method':'native_word'}}
    parsed = [smart_parse_service._to_dict(q,i) for i,q in enumerate(_heuristic_parse(source))]
    result = prepare_document_preview(doc, {'questions':parsed,'total_count':len(parsed),'mode':'heuristic'})
    assert result['total_count'] == 1
    assert result['questions'][0]['content_full'] == '写出图形答案'
    assert result['questions'][0]['answer'] == '见图 {{img:0}}'
    assert result['unassigned_image_urls'] == []


@pytest.mark.parametrize('preface', ['【解析】下面是练习题\n','【例1】前一题正文\n【答案】甲\n【知识点2】定义\n【分析】以下练习\n'])
def test_solution_words_in_preface_do_not_hide_actual_questions(preface):
    from app.services.question_blocks import expected_questions
    text = preface+'1. 第一题正文\n答案：乙\n2. 第二题正文\n答案：丙'
    questions = _heuristic_parse(text)
    assert expected_questions(text) == len(questions) == (3 if preface.startswith('【例1】') else 2)
    assert [q.answer for q in questions][-2:] == ['乙','丙']
