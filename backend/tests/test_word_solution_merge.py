from collections import Counter
import re
import pytest
from app.exceptions import BadRequestError
from app.services.smart_parse_service import _heuristic_parse

SOURCE = '''【巩固练习】
一、选择题
1. 选择甲 {{img:0}}
A. 甲 B. 乙
2. 选择乙
A. 甲 B. 乙
二、填空题
1. 填入 $x$ 的值____
三、解答题
1. 求 $y$ 的值 {{img:1}}
【答案与解析】
一、选择题
1.【答案】A
【解析】甲的依据。
2. 【答案】B
二、填空题
1. 【答案】$2$
三、解答题
{{img:2}}1. 【解析】由 $y=3$ 得结论。
'''


def test_separate_solutions_match_section_and_number_without_creating_extra_questions():
    from app.services.word_solution_merge import merge_word_sections
    text,metadata=merge_word_sections(SOURCE)
    questions=_heuristic_parse(text)
    assert len(questions)==4
    assert [q.type for q in questions]==[1,1,4,5]
    assert [q.answer for q in questions]==['A','B','$2$','']
    assert questions[0].explanation=='甲的依据。'
    assert '{{img:2}}' in questions[3].explanation
    assert 'y=3' in questions[3].explanation
    assert metadata['merged_solution_sections'] is True
    assert Counter(re.findall(r'\{\{img:\d+\}\}',text))==Counter(re.findall(r'\{\{img:\d+\}\}',SOURCE))
    assert Counter(re.findall(r'\$[^$]+\$',text))==Counter(re.findall(r'\$[^$]+\$',SOURCE))


def test_no_explicit_solution_section_keeps_input_exactly():
    from app.services.word_solution_merge import merge_word_sections
    text='1. 原题\n【答案】A\n2. 原题\n【解析】原解析'
    assert merge_word_sections(text)==(text,{})


@pytest.mark.parametrize('heading',['答案与解析','参考答案及解析'])
def test_combined_solution_heading_is_preserved_without_inventing_an_answer(heading):
    from app.services.word_solution_merge import merge_word_sections
    source=('三、解答题\n13. 第一题{{img:0}}\n14. 第二题\n【答案与解析】\n三、解答题\n'
            f'13.【{heading}】\n(1)推导$x=2$。\n{{{{img:1}}}}\n14.【{heading}】\n(1)证明原结论。')
    merged,metadata=merge_word_sections(source)
    questions=_heuristic_parse(merged)
    assert len(questions)==2
    assert [record['number'] for record in metadata['source_question_ids']]==[13,14]
    assert questions[0].answer=='' and questions[1].answer==''
    assert '推导$x=2$' in questions[0].explanation
    assert '{{img:1}}' in questions[0].explanation
    assert '证明原结论' in questions[1].explanation
    assert Counter(re.findall(r'\{\{img:\d+\}\}',merged))==Counter(re.findall(r'\{\{img:\d+\}\}',source))


def test_combined_solution_heading_inside_a_literal_stays_content():
    from app.services.solution_sections import split_solution_sections
    source='阅读“【答案与解析】不是此题分隔符”与$【答案与解析】$。\n【答案】A'
    result=split_solution_sections(source)
    assert result.answer=='A'
    assert '“【答案与解析】不是此题分隔符”' in result.content
    assert '$【答案与解析】$' in result.content


def test_missing_solution_stays_unknown():
    from app.services.word_solution_merge import merge_word_sections
    source=SOURCE.replace('2. 【答案】B\n','')
    text,_=merge_word_sections(source)
    questions=_heuristic_parse(text)
    assert len(questions)==4
    assert questions[1].answer=='' and questions[1].uncertain


@pytest.mark.parametrize('source',[
    SOURCE.replace('2. 【答案】B','1. 【答案】B'),
    SOURCE.replace('2. 【答案】B','3. 【答案】B'),
    SOURCE.replace('一、选择题\n1.【答案】A','四、选择题\n1.【答案】A'),
])
def test_ambiguous_or_unmatched_solutions_are_not_silently_dropped(source):
    from app.services.word_solution_merge import merge_word_sections
    with pytest.raises(BadRequestError):
        merge_word_sections(source)


@pytest.mark.parametrize('answer_lines',[
    '1. 【答案】$2$\n2. $3$',
    '1. 【解析】甲依据\n2.\n【答案】$3$',
])
def test_unlabelled_next_solution_cannot_become_the_previous_answer(answer_lines):
    from app.services.word_solution_merge import merge_word_sections
    text='一、填空题\n1. 甲____\n2. 乙____\n【答案与解析】\n一、填空题\n'+answer_lines
    with pytest.raises(BadRequestError):
        merge_word_sections(text)


def test_explicit_multi_choice_type_and_compact_answer_survive_merge_and_preview():
    from app.services.word_solution_merge import merge_word_sections
    from app.services.document_fidelity import prepare_document_preview
    from app.services.smart_parse_service import smart_parse_service
    text='一、多选题\n1. 请选择所有正确选项\nA. 甲 B. 乙 C. 丙\n【答案与解析】\n一、多选题\n1.【答案】AB'
    merged,metadata=merge_word_sections(text)
    parsed=_heuristic_parse(smart_parse_service._clean_text(merged))
    assert len(parsed)==1 and parsed[0].type==2 and parsed[0].answer==['A','B']
    question=smart_parse_service._to_dict(parsed[0],0)
    question.update(type=1,answer='AB')
    doc={'text':merged,'image_count':0,'image_urls':[],
         'extraction':{**metadata,'method':'native_word'}}
    result=prepare_document_preview(doc,{'mode':'ai','questions':[question],'total_count':1})
    assert result['mode']=='heuristic'
    assert result['questions'][0]['type']==2 and result['questions'][0]['answer']==['A','B']
