"""Pair explicit Word solution sections by section identity and original number.

No answer inference and no fuzzy pairing. Ambiguous references must be fixed by
the owner instead of being silently dropped or attached to another question.
"""
from collections import Counter
import re

from app.exceptions import BadRequestError
from app.services.solution_sections import solution_line_context, starts_solution_section

SECTION = re.compile(r'(?P<ordinal>[一二三四五六七八九十百零〇]+)[、.．][ \t]*'
    r'(?P<title>选择题|单选题|多选题|填空题|判断题|解答题|简答题)(?:[ \t]*[（(][^\n]*[）)])?')
SOLUTIONS = re.compile(r'(?:【(?:答案与解析|参考答案(?:及解析)?|答案解析)】|答案与解析|参考答案(?:及解析)?)')
NUMBER = re.compile(r'^[ \t]*(?P<images>(?:\{\{img:\d+\}\}[ \t]*)*)'
    r'(?P<number>\d{1,4})(?:[.．](?!\d)|[、)）])[ \t]*(?P<rest>.*)$')
TYPES = {'选择题':1,'单选题':1,'多选题':2,'填空题':4,'判断题':3,'解答题':5,'简答题':5}


def invalid():
    raise BadRequestError('Word正文与独立答案区题号重复、缺失或无法唯一匹配；请核对题型章节及原题号后导入')


def sections(lines):
    literals,_ = solution_line_context(lines)
    prefix, groups = [], []
    seen = set()
    for index,line in enumerate(lines):
        heading = SECTION.fullmatch(line.strip()) if index not in literals else None
        if heading:
            title = heading['title']
            key = (heading['ordinal'],TYPES[title])
            if key in seen:
                invalid()
            seen.add(key)
            groups.append({'key':key,'title':title,'lines':[]})
        elif groups:
            groups[-1]['lines'].append(line)
        else:
            prefix.append(line)
    return prefix,groups


def items(group, *, answers, valid_numbers=()):
    result = {}
    current = None
    previous = -1
    lines = group['lines']
    literals,_ = solution_line_context(lines)
    for index,line in enumerate(lines):
        match = NUMBER.match(line) if index not in literals else None
        if answers and match and not (starts_solution_section(match['rest'])
                or re.match(r'^(?:解|证明)[：:]',match['rest'])):
            if int(match['number']) in valid_numbers and int(match['number']) != current:
                invalid()
            match = None  # Numbered reasoning steps stay inside their solution.
        if match:
            number = int(match['number'])
            if not 0 < number <= 9999 or number <= previous:
                invalid()
            previous,current = number,number
            rest,prefix = match['rest'],match['images'].strip()
            if answers:
                if re.match(r'^(?:解|证明)[：:]',rest):
                    rest = '【解析】'+rest
                if prefix:
                    heading = re.match(r'(?:【(?:解析|分析|详解|解答)】[：:]?|(?:解析|分析|详解|解答)[：:])',rest)
                    if not heading:
                        invalid()
                    rest = rest[:heading.end()]+'\n'+prefix+'\n'+rest[heading.end():]
            elif prefix:
                rest = prefix+'\n'+rest
            result[number] = [rest]
        elif current is not None:
            result[current].append(line)
        elif line.strip():
            invalid()
    if not result:
        invalid()
    return {number:'\n'.join(content).strip() for number,content in result.items()}


def merge_word_sections(text, *, figure_rows=None, images=()):
    lines = text.splitlines()
    literals,_ = solution_line_context(lines)
    markers = [index for index,line in enumerate(lines)
               if index not in literals and SOLUTIONS.fullmatch(line.strip())]
    if not markers:
        return text,{}
    if len(markers) != 1:
        invalid()
    cut = markers[0]
    body_prefix,body = sections(lines[:cut])
    answer_prefix,answers = sections(lines[cut+1:])
    if not body or not answers:
        return text,{}  # A heading alone is not evidence of two numbered sections.
    body_items = {group['key']:items(group,answers=False) for group in body}
    unassigned = []
    if figure_rows:
        from app.services.word_figure_pairs import resolve_figure_pairs
        references = Counter(re.findall(r'\{\{img:\d+\}\}', text))
        unassigned = resolve_figure_pairs(body_items, figure_rows, images, references)
    solutions = {}
    for group in answers:
        for number,content in items(group,answers=True,valid_numbers=body_items.get(group['key'],{})).items():
            solutions[(group['key'],number)] = content
    result = ['\n'.join(body_prefix+answer_prefix).strip()]
    source_ids = []
    for group in body:
        for number,content in body_items[group['key']].items():
            solution = solutions.pop((group['key'],number),None)
            index = len(source_ids)+1
            if index > 500:
                invalid()
            block = f'【题目{index}】（{group["title"]}，原题{number}）\n'+content
            if solution is not None:
                block += '\n'+solution
            result.append(block)
            source_ids.append({'index':index,'section':group['key'][0],
                               'type':group['key'][1],'number':number,'has_solution':solution is not None})
    if solutions:
        invalid()
    merged = '\n'.join(part for part in result if part)
    preserved = merged + ''.join(f'{{{{img:{i}}}}}' for i in unassigned)
    for pattern in (r'\{\{img:\d+\}\}',r'(?<!\\)\$[^$]+(?<!\\)\$'):
        if Counter(re.findall(pattern,text)) != Counter(re.findall(pattern,preserved)):
            invalid()
    metadata = {'merged_solution_sections':True,'source_question_ids':source_ids}
    if unassigned:
        metadata['unassigned_figure_indices'] = unassigned
    return merged, metadata
