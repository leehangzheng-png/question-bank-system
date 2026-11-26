"""Lossless section boundaries shared by rule import and explicit draft splitting."""
from dataclasses import dataclass
import re
from app.exceptions import BadRequestError


_HEADINGS = re.compile(
    r'【[ \t]*(?P<bracket>正确答案|参考答案及解析|答案与解析|答案解析|答案|解析|分析|详解|解答|点睛)[ \t]*】[ \t]*[：:]?[ \t]*'
    r'|(?m:^[ \t]*(?P<plain>正确答案|参考答案及解析|答案与解析|答案解析|答案|解析|分析|详解|解答|点睛|Answer|Explanation)[ \t]*[：:][ \t]*)',
    re.IGNORECASE,
)
_ANSWERS = {'答案', '正确答案', 'answer'}
_GENERIC_EXPLANATION = {'解析', '答案解析', '答案与解析', '参考答案及解析', 'explanation'}
_LITERALS = re.compile(r'“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"\n]*"|`[^`]*`|\$\$[\s\S]*?\$\$|\$[^$\n]*\$')


def _literal_spans(text):
    matches = list(_LITERALS.finditer(text))
    for match in matches:
        value = match[0]
        # A mismatched/repeated opening quote must not pair with a later
        # question's closing quote and hide all intervening explicit labels.
        # Balanced multiline quotations remain literal; do not repair source
        # punctuation or guess where an ambiguous quotation should end.
        if (value[0] in '“‘「『' and '\n' in value and value.count(value[0]) > 1
                and re.search(r'\n\s*【\s*(?:题目|例(?:题)?|变式)\s*\d+', value)):
            raise BadRequestError('源文档存在跨题未配对引号；请修正原件引号后重新导入')
    return matches


@dataclass(frozen=True)
class SolutionSections:
    content: str
    answer: str | None = None
    explanation: str | None = None
    detected: bool = False
    ambiguous: bool = False


def starts_solution_section(line: str) -> bool:
    """Question cutting must keep numbered steps under explicit solution headings."""
    return _HEADINGS.match(line.lstrip()) is not None


def solution_line_context(lines: list[str]) -> tuple[set[int], set[int]]:
    """Locate literal line starts and real solution headings in one source scan."""
    literals = _literal_spans('\n'.join(lines))
    literal_lines, solution_lines = set(), set()
    literal_index, offset = 0, 0
    for index, line in enumerate(lines):
        position = offset + len(line) - len(line.lstrip())
        while literal_index < len(literals) and literals[literal_index].end() <= position:
            literal_index += 1
        if literal_index < len(literals) and literals[literal_index].start() <= position < literals[literal_index].end():
            literal_lines.add(index)
        elif starts_solution_section(line):
            solution_lines.add(index)
        offset += len(line) + 1
    return literal_lines, solution_lines


def split_inline_choice_answer(text: str) -> tuple[str, str | None]:
    """Legacy inline answer after choices; quoted/math literals remain content."""
    matches = list(re.finditer(r'(?:正确答案|答案)[：:]\s*([^\n]+)\s*$', text))
    if len(matches) != 1:
        return text, None
    match = matches[0]
    if any(literal.start() <= match.start() < literal.end() for literal in _literal_spans(text)):
        return text, None
    before = text[:match.start()]
    if len(re.findall(r'(?<!\S)[A-F][.、)）]\s*', before)) < 2:
        return text, None
    return before.strip(), match[1].strip()


def split_solution_sections(text: str) -> SolutionSections:
    """First heading must start a line; later bracket headings may be chained.

    Keep all subanswers and original explanation labels. Repeated answer headings
    are ambiguous and leave the entire source untouched for human review.
    """
    headings = []
    literals = _literal_spans(text)
    literal_index = 0
    for match in _HEADINGS.finditer(text):
        while literal_index < len(literals) and literals[literal_index].end() <= match.start():
            literal_index += 1
        if literal_index < len(literals) and literals[literal_index].start() <= match.start() < literals[literal_index].end():
            continue
        if not headings and text[text.rfind('\n', 0, match.start()) + 1:match.start()].strip():
            continue
        headings.append(match)
    if not headings:
        return SolutionSections(content=text)
    if sum((m.group('bracket') or m.group('plain')).lower() in _ANSWERS for m in headings) > 1:
        return SolutionSections(content=text, detected=True, ambiguous=True)

    answer = None
    explanations = []
    for index, match in enumerate(headings):
        label = (match.group('bracket') or match.group('plain')).lower()
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        body = text[match.end():end].strip()
        if label in _ANSWERS:
            answer = body
        else:
            # Preserve named reasoning stages; generic 解析 keeps its legacy body.
            explanations.append(body if label in _GENERIC_EXPLANATION else text[match.start():end].strip())
    # Canonical image references can own assets; malformed/unrestored markers
    # stay in the source until the document's reference validator can resolve them.
    if answer and ('{{img:' in re.sub(r'\{\{img:(?:0|[1-9]\d*)\}\}', '', answer) or '[附图' in answer):
        return SolutionSections(content=text, detected=True, ambiguous=True)
    return SolutionSections(
        content=text[:headings[0].start()].strip(), answer=answer,
        explanation='\n'.join(explanations) if explanations else None, detected=True,
    )
