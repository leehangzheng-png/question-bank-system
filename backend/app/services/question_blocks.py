"""规则切题、AI分块和题数统计共用的题目边界。"""
import re
from app.exceptions import BadRequestError
from app.services.solution_sections import split_solution_sections, solution_line_context

_CHINESE_NONZERO = r'[一二三四五六七八九]'
_CHINESE_HUNDRED = rf'{_CHINESE_NONZERO}百(?:{_CHINESE_NONZERO}十{_CHINESE_NONZERO}?|[〇零]{_CHINESE_NONZERO})?'
CHINESE_UNIT_NUMBER = rf'(?:{_CHINESE_NONZERO}千(?:{_CHINESE_HUNDRED}|[〇零](?:{_CHINESE_NONZERO}十{_CHINESE_NONZERO}?|{_CHINESE_NONZERO}))?|{_CHINESE_HUNDRED}|[〇零])'
CHINESE_DIGITAL_NUMBER = r'[一二三四五六七八九][〇一二三四五六七八九]{1,3}'
TAIWANESE_DIGITAL_NUMBER = r'(?:[一二三四五六七八九][○一二三四五六七八九]{1,3}|○)'
CHINESE_DOT_NUMBER = rf'(?:{TAIWANESE_DIGITAL_NUMBER}|{CHINESE_UNIT_NUMBER}|{CHINESE_DIGITAL_NUMBER})'
CHINESE_NUMBER = rf'(?:{CHINESE_UNIT_NUMBER}|{CHINESE_DIGITAL_NUMBER}|{TAIWANESE_DIGITAL_NUMBER}|[二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])'
CHINESE_PREFIX = rf'(?!{CHINESE_DOT_NUMBER}[.．]\d)(?:第\s*{CHINESE_NUMBER}\s*题|{CHINESE_NUMBER}[.．、)）])'
# A decimal at the start of a table cell or paragraph is source data. Only
# an explicit separator (or a space after the period) establishes a number.
NUMBER_PREFIX = r'\d{1,4}(?:[.．](?!\d)|[、)）])'
PREFIX = rf'(?:【\s*(?:题目\s*\d+|例(?:题)?\s*\d+|变式\s*\d+(?:\s*[-—－]\s*\d+)*)\s*】|第\s*\d{{1,4}}\s*题|Q\d{{1,4}}(?!\d)[.．、)）]?|{NUMBER_PREFIX}|[①-⑳][.．、)）]?|{CHINESE_PREFIX})'
SOURCE_START = re.compile(r'^\s*【\s*题目\s*\d+\s*】')
SUB_QUESTION = re.compile(r'[（(]\s*\d{1,2}\s*[）)]')
CIRCLED_VALUE = {chr(0x2460 + step): step + 1 for step in range(20)}
CIRCLED_SCAN = re.compile('|'.join(CIRCLED_VALUE))
EXAMPLE_START = re.compile(r'^\s*【\s*(?:例(?:题)?\s*\d+|变式\s*\d+(?:\s*[-—－]\s*\d+)*)\s*】')
# 任意方括号小节标题（【即学即练1】/【典例2】/【答案】…）。它结束前面的知识点区段：
# 讲义里的题都在这类小节里，若不结束知识区，题干会被知识区信号过滤整体丢掉。
SECTION_TAG = re.compile(r'^\s*【[^】]{1,24}】')
HEADING = re.compile(rf'^\s*(?:【\s*(?:知识点|题型)\d*[^】]*】|知识点\s*\d+(?![\d\u4e00-\u9fa5])|(?:{CHINESE_UNIT_NUMBER}|{CHINESE_DIGITAL_NUMBER}|{TAIWANESE_DIGITAL_NUMBER}|[一二三四五六七八九十]+)[、.．]\s*(?:单选|多选|判断|填空|简答|选择|解答)题'
                     r'(?:[ \t]*[（(](?:[共每小本大题计满分\d \t，,、.．:：]+|(?:本题|本大题|每题|每小题|在每小题)[^）)\r\n?？]+)[）)])?[:：]?[ \t]*(?=\r?\n|$))')
# 标题不是题号：空行回退、题数统计和正文去前缀必须采用相同判断。
START = re.compile(r'^(?!' + HEADING.pattern + r')\s*' + PREFIX + r'\s*')


def _question_signal(lines, index, literal_lines):
    body = START.sub('', lines[index])
    if _has_own_answer(lines, index, literal_lines):
        return True
    if re.search(r'不是.*题|定义|性质|法则|概念|分类|说明|方法', body):
        return False
    return bool(re.search(r'第[一二三四五六七八九十\d]+题|[?？]|^(?:求|计算|判断|选择|选出|如图|下列)', body))


def _has_own_answer(lines, index, literal_lines):
    end = index + 1
    while end < len(lines):
        if end not in literal_lines and (START.match(lines[end]) or HEADING.match(lines[end])):
            break
        end += 1
    return split_solution_sections('\n'.join(lines[index:end])).answer is not None


def _number_value(line):
    numeric = re.match(r'^\s*(\d{1,4})([.．、)）])', line)
    if numeric:
        return int(numeric[1])
    circle = re.match(r'^\s*([①-⑳])', line)
    return CIRCLED_VALUE[circle[1]] if circle else None


def _front_matter_lines(lines, literal_lines, solution_lines=frozenset()):
    """卷首：第一个区段标题之前、且标题之后题号重新开始的那些行不是题。

    语料形态是「课程标准 / 学习目标 / ①②③④ / 1.2.3.4.」然后才进「知识点01 …」区段。
    只有当标题之后的题号**从头再来**（≤ 卷首最大编号）时才认定卷首，否则那是同一套题号，
    一行都不动——原卷版这类没有区段标题的文档因此完全不受影响。
    """
    # 只在「有知识点区段」的讲义里成立：那是唯一一种"卷首列表 + 知识点 + 题"三段落共存的形态。
    # 普通文档（含【答案】/【详解】开头的）一律不认卷首，避免误吞第一道题。
    heading = next((index for index, line in enumerate(lines)
                    if index not in literal_lines
                    and re.match(r'^\s*(?:【\s*知识点|知识点\s*\d)', line)), None)
    if heading is None or heading == 0:
        return set()
    before = [index for index in range(heading)
              if index not in literal_lines and index not in solution_lines and START.match(lines[index])]
    if not before:
        return set()
    after = [index for index in range(heading + 1, len(lines))
             if index not in literal_lines and index not in solution_lines
             and START.match(lines[index])]
    if not after:
        return set()
    first_after = _number_value(lines[after[0]])
    biggest_before = max((_number_value(lines[index]) or 0) for index in before)
    if first_after is None or first_after > biggest_before:
        return set()
    return set(before)


def _circled_value(line):
    match = re.match(r'^\s*([①-⑳])', line)
    return CIRCLED_VALUE[match[1]] if match else None


def _stem_circled_enumeration(lines, index, literal_lines, solution_lines, parent_start, question_kind):
    """题干里的圈号枚举是不是子项（三类证据，都来自真实原件）。

    A 一行内出现 ≥2 个升序圈号：一行只能承载一个题号；
    B 圈号序列之后、本块答案标题之前还有题干正文（选项/图/设问）；
    C 答案标题按圈号逐项作答（【答案】①③④），说明圈号是被回答的对象。

    三条都要求本块已有题号族（question_kind 非空）且**块内尚未出现答案标题**：
    上一题解析完之后出现的 ① 仍按新题处理（真实语料里它就是新题）。
    三条都不成立时保持原有拒绝，见 test_evidence_absent_keeps_explicit_rejection。
    """
    if question_kind is None:
        return False
    if any(position in solution_lines for position in range(parent_start, index)):
        return False
    value = _circled_value(lines[index])
    if value is None:
        return False
    inline = [CIRCLED_VALUE[char] for char in CIRCLED_SCAN.findall(lines[index])]
    if len(inline) >= 2 and inline == sorted(inline) and len(set(inline)) == len(inline):
        return True
    run_end, step = index, 0
    while True:
        following = run_end + 1
        if following >= len(lines) or following in literal_lines:
            break
        following_value = None if following in solution_lines else _circled_value(lines[following])
        if following_value == value + step + 1:
            run_end, step = following, step + 1
            continue
        break
    answer = next((position for position in range(run_end + 1, len(lines)) if position in solution_lines), None)
    if answer is None:
        return False
    if any(lines[position].strip() and position not in solution_lines and not START.match(lines[position])
           for position in range(run_end + 1, answer)):
        return True
    block_end = next((position for position in range(answer + 1, len(lines))
                      if position not in literal_lines
                      and (START.match(lines[position]) or HEADING.match(lines[position]))), len(lines))
    labels = CIRCLED_SCAN.findall('\n'.join(lines[answer:block_end]))
    return len(labels) >= 2


def _start_lines(lines, source_markers, context=None):
    literal_lines, solution_lines = context if context is not None else solution_line_context(lines)
    front_matter = _front_matter_lines(lines, literal_lines, solution_lines)
    starts = set()
    knowledge = False
    in_solution = False
    in_example = False
    parent_start = 0
    question_kind = None
    subanswer_kind = None
    special_steps = set()
    stem_run = False
    circled_last = 0
    sub_question = False
    for index,line in enumerate(lines):
        if index in literal_lines:
            continue
        # 圈号枚举的历史按整行统计并取"最近出现值"：语料里 ① 常写在"解："之后
        # 或与母题的 ①-⑤ 条件枚举同行，只看行首或取最大值都会把续行的 ②③
        # 误判成新题（实测 147 份整份拒绝）。
        previous_circled, previous_sub = circled_last, sub_question
        found = [CIRCLED_VALUE[char] for char in CIRCLED_SCAN.findall(line)]
        if found:
            circled_last = found[-1]
        if SUB_QUESTION.search(line):
            sub_question = True
        if HEADING.match(line):
            knowledge = bool(re.match(r'^\s*(?:【\s*知识点|知识点\s*\d)', line))
            in_solution = False
            in_example = False
            parent_start = index + 1
            subanswer_kind = None
            special_steps.clear()
            stem_run = False
            question_kind = None
            circled_last = 0
            sub_question = bool(SUB_QUESTION.search(line))
        elif START.match(line) and (not source_markers or SOURCE_START.match(line)):
            if index in front_matter and not _has_own_answer(lines, index, literal_lines):
                # 卷首条目（学习目标/课程标准的 ①②③④ 与 1.2.3.4.）不是题。
                continue
            example = bool(EXAMPLE_START.match(line))
            numeric = re.match(r'^\s*(\d{1,4})([.．、)）])', line)
            # Numbered rules/conditions before an example's answer belong to
            # that example. A heading or completed solution can introduce a
            # normal numbered exercise again; this is not a global scheme.
            if in_example and not in_solution and numeric:
                continue
            kind = numeric[2].translate(str.maketrans({'．':'.','）':')'})) if numeric else 'explicit'
            circle = re.match(r'^\s*([①-⑳])', line)
            chinese = re.match(r'^\s*' + CHINESE_PREFIX, line)
            special = 'circled' if circle else 'chinese' if chinese else None
            special_name = '带圈' if circle else '中文'
            if knowledge and not line.lstrip().startswith('【') and not _question_signal(lines,index,literal_lines):
                continue
            if special:
                own_answer = _has_own_answer(lines, index, literal_lines)
                if (circle and question_kind not in (None, 'circled', 'chinese')
                        and previous_circled > 0
                        and CIRCLED_VALUE[circle[1]] == previous_circled + 1
                        and (not own_answer or previous_sub or stem_run)):
                    # 主体题号族已确立为【例N】/【变式N】/普通数字，且本块内已经
                    # 出现过更早的圈号并单调续行时，圈号是枚举子项：
                    # 没有自己的答案（解析步骤 ①②③），或块内已有（1）（2）子问
                    # 标记（答案属于母题，如 ①3万，②17.4万人），或这一串枚举已由
                    # stem_run 判定为题干子项（见 _stem_circled_enumeration）。
                    # 首个圈号（previous_circled==0）、重启、跳号、或"圈号行自带
                    # 答案且块内既无子问标记也无枚举证据"（十进制回退转圈号编号的
                    # 真实题界）一律回到原有判定，该拒仍拒。
                    continue
                if not own_answer:
                    first_step = circle[1] == '①' if circle else bool(re.match(r'^\s*(?:一[.．、)）]|第\s*一\s*题)', line))
                    if question_kind not in (None, 'circled', 'chinese') and (
                        not in_solution or first_step or special in special_steps
                    ):
                        if (circle and question_kind == 'explicit' and first_step and not in_solution
                                and not any(position in solution_lines
                                            for position in range(parent_start, index))):
                            # 具名题号族（【例N】/【变式N】/【题目N】/第N题）的题干里，
                            # 从 ① 起的枚举是子项；本块还没出现答案标题，说明还在题干区。
                            # 普通数字题号族不享受这条（带圈仍可能是题号，该拒仍拒）。
                            stem_run = True
                        special_steps.add(special)
                        continue
                    raise BadRequestError(f'{special_name}编号存在题目/子项歧义；请改用普通题号或显式【题目N】标记后导入')
                if question_kind is not None and not in_solution:
                    if circle and _stem_circled_enumeration(
                            lines, index, literal_lines, solution_lines, parent_start, question_kind):
                        # 题干内的圈号枚举：本行是子项，后续 ②③④ 由上面的单调续行接管。
                        special_steps.add(special)
                        stem_run = True
                        continue
                    raise BadRequestError(f'{special_name}编号存在题干/下一题歧义；请改用普通题号或显式【题目N】标记后导入')
                kind = special
            if in_solution and numeric and question_kind in ('circled', 'chinese'):
                if not _has_own_answer(lines, index, literal_lines):
                    parent_name = '带圈' if question_kind == 'circled' else '中文'
                    raise BadRequestError(f'{parent_name}编号后存在普通题号/子步骤歧义；请改用统一题号或显式【题目N】标记后导入')
            elif (in_solution and numeric and kind == ')' and kind != question_kind
                    and not _has_own_answer(lines, index, literal_lines)
                    and any(re.match(r'^\s*[（(]\s*' + re.escape(numeric[1]) + r'\s*[）)]', lines[prior])
                            for prior in range(parent_start, index) if prior not in literal_lines)):
                # A source typo such as 3) in the worked solution still
                # belongs to its already-declared (3) subpart. Keep the exact
                # source line; a separate answer can still establish a new Q.
                continue
            elif in_solution and numeric and kind != question_kind and (int(numeric[1]) == 1 or kind == subanswer_kind):
                subanswer_kind = kind
                continue
            if numeric and len(numeric[1]) == 4:
                if not _has_own_answer(lines, index, literal_lines):
                    raise BadRequestError('四位编号存在题目/数值/步骤歧义；请改用第N题或显式【题目N】标记后导入')
                if question_kind is not None and not in_solution:
                    raise BadRequestError('四位编号存在题干/下一题歧义；请改用第N题或显式【题目N】标记后导入')
            knowledge = False
            starts.add(index)
            parent_start = index
            question_kind = kind
            in_example = example
            in_solution = False
            subanswer_kind = None
            special_steps.clear()
            stem_run = False
            circled_last = 0
            sub_question = bool(SUB_QUESTION.search(line))
        elif question_kind is not None and index in solution_lines:
            in_solution = True
            stem_run = False
        elif SECTION_TAG.match(line):
            knowledge = False
    return starts


def split_for_chunks(text: str) -> list[str]:
    offsets = []
    offset = 0
    lines = text.splitlines(keepends=True)
    # Context uses canonical line breaks; offsets below retain original line breaks.
    logical_lines = text.splitlines()
    context = solution_line_context(logical_lines)
    source_markers = any(SOURCE_START.match(line) for index, line in enumerate(logical_lines) if index not in context[0])
    starts = _start_lines(logical_lines, source_markers, context)
    for index,line in enumerate(lines):
        if index in starts:
            offsets.append(offset)
        offset += len(line)
    positions = sorted(set([0, *offsets, len(text)]))
    segments = [text[start:end] for start, end in zip(positions, positions[1:]) if text[start:end].strip()]
    if offsets and _front_matter_lines(logical_lines, context[0], context[1]):
        # 卷首（学习目标/课程标准）连同它所在的知识区正文都不属于任何一道题，
        # 与 question_blocks 丢掉首个无题号块的口径保持一致。
        segments = segments[1:]
    return segments


def question_blocks(text: str) -> list[str]:
    lines = text.splitlines()
    context = solution_line_context(lines)
    has_boundaries = any(START.match(line) for index, line in enumerate(lines) if index not in context[0])
    if not has_boundaries:
        return [block.strip() for block in re.split(r'\n\s*\n', text) if block.strip()]
    result = []
    current = []
    source_markers = any(SOURCE_START.match(line) for index, line in enumerate(lines) if index not in context[0])
    starts = _start_lines(lines, source_markers, context)
    # 知识点区段是讲义正文，不是题干：既不单独成块，也不背到下一道题身上。
    in_knowledge = False
    for index,line in enumerate(lines):
        if index not in context[0] and source_markers and HEADING.match(line):
            if current:
                current.append(line)
            continue
        if index not in context[0] and HEADING.match(line):
            if current:
                result.append('\n'.join(current).strip())
                current = []
            in_knowledge = bool(re.match(r'^\s*(?:【\s*知识点|知识点\s*\d)', line))
        elif index in starts:
            if current:
                result.append('\n'.join(current).strip())
            current = [line]
            in_knowledge = False
        elif current or not in_knowledge:
            if current:
                current.append(line)
    if current:
        result.append('\n'.join(current).strip())
    return result


def expected_questions(text: str) -> int:
    return sum(bool(START.match(block)) for block in question_blocks(text))
