"""同步讲义族的卷首与知识区：学习目标/知识点不是题（P4 第二轮）。

语料形态（35 份「2024年X年级数学同步精品讲义」）：
卷首 课程标准/学习目标 + ①②③④ 与 1.—4. 目标条目，随后是「知识点01 …」（无方括号的区段标题），
真正的题在「【即学即练N】」小节里、答案在「【解答】」里（本族没有【答案】）。
"""
import pytest

from app.exceptions import BadRequestError
from app.services.question_blocks import expected_questions, split_for_chunks, question_blocks
from app.services.smart_parse_service import _heuristic_parse

LECTURE = (
    '{{img:0}}第01讲 三角形有关的线段\n'
    '课程标准\n'
    '学习目标\n'
    '①三角形的认识与分类\n'
    '②三角形的三边关系\n'
    '③三角形的中线、高线以及角平分线\n'
    '④三角形的稳定性\n'
    '1. 认识三角形并了解三角形的相关元素。\n'
    '2. 掌握三角形的三边关系，能够利用三边关系解题。\n'
    '知识点01  三角形的认识与分类\n'
    '1. 三角形的认识：\n'
    '由三条不在同一直线上的线段首尾顺次连接组成的图形。\n'
    '2. 三角形的分类：\n'
    '三角形可按边或角进行分类。\n'
    '【即学即练1】\n'
    '1．图中共有三角形 _____个．\n'
    '{{img:9}}\n'
    '【解答】解：（1）共3个；（2）共2个．\n'
    '【即学即练2】\n'
    '2．关于三角形的分类，则（　　）\n'
    'A．甲、乙两种分法均正确\n'
    'B．甲、乙两种分法均错误\n'
    '【解答】解：故选：B．\n'
)


def test_lecture_front_matter_and_knowledge_points_are_not_questions():
    blocks = question_blocks(LECTURE)
    assert len(blocks) == expected_questions(LECTURE) == len(split_for_chunks(LECTURE)) == 2
    assert '学习目标' not in ''.join(blocks)
    # 知识点区的正文既不是题，也不该并进下一题（否则每道题都背一段讲义）。
    assert '三角形的认识：' not in ''.join(blocks)
    assert blocks[0].startswith('1．图中共有三角形')
    assert blocks[1].startswith('2．关于三角形的分类')


def test_first_question_keeps_its_own_section_context():
    parsed = _heuristic_parse(LECTURE)
    assert [q.content for q in parsed] == [
        '图中共有三角形 _____个．\n{{img:9}}',
        '关于三角形的分类，则（　　）\nA．甲、乙两种分法均正确\nB．甲、乙两种分法均错误',
    ]


def test_document_without_any_section_keeps_its_questions():
    """没有区段标题的普通文档不受影响：不因为它先出现题号就丢题。"""
    text = '1. 计算甲。\n答案：1\n2. 计算乙。\n答案：2'
    assert expected_questions(text) == 2


def test_plain_numbered_question_before_a_heading_is_kept():
    """卷首判断只吃掉「没有自己答案」的卷首条目；带答案的第一题仍算题。"""
    text = '1. 计算甲。\n答案：1\n一、选择题（共2小题）\n2. 计算乙。\n答案：2'
    assert expected_questions(text) == 2
