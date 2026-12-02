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
# A repeated opening quote inside one literal can only be pointing at a later
# question's closing quote. The condition is spelled without nesting an
# optional group inside the alternation.
_NESTED_QUESTION = re.compile(r'\n\s*【\s*(?:题目|例题|例|变式)\s*\d+')
_QUOTE_CLOSERS = {'“': '”', '‘': '’', '「': '」', '『': '』'}
# Only these characters can start a literal, so the scan can skip ahead in C
# instead of walking every character in Python.
_LITERAL_OPENERS = re.compile(r'[“”‘’「」『』"' + '`' + r'$]')


@dataclass(frozen=True)
class LiteralSpan:
    """A quoted or math literal located in the source text."""

    start_index: int
    end_index: int
    text: str

    def start(self) -> int:
        return self.start_index

    def end(self) -> int:
        return self.end_index


class _ForwardSearch:
    """Memoised forward text search for a scan that only moves rightwards.

    Literal scanning only ever asks "where is the next occurrence at or after
    this position". Remembering the last answer keeps the pass linear: a
    document full of unpaired openers cannot make the scan rescan its tail once
    per opener, which is what the former single alternation did.
    """

    __slots__ = ('_text', '_memo')

    def __init__(self, text: str):
        self._text = text
        self._memo: dict[str, tuple[int, int | None]] = {}

    def at_or_after(self, needle: str, start: int) -> int | None:
        cached = self._memo.get(needle)
        if cached is not None:
            searched_from, found = cached
            if found is not None:
                if found >= start:
                    return found
            elif searched_from <= start:
                return None
        found = self._text.find(needle, start)
        position = None if found < 0 else found
        self._memo[needle] = (start, position)
        return position


def _same_line(search: _ForwardSearch, needle: str, start: int) -> int | None:
    """Return the next occurrence of needle only if no newline comes first."""
    end = search.at_or_after(needle, start)
    if end is None:
        return None
    newline = search.at_or_after('\n', start)
    if newline is not None and newline < end:
        return None
    return end


def _scan_literals(text: str) -> list[LiteralSpan]:
    """Locate literals left to right without regex backtracking.

    Per position the grammar is: a curly-quote pair, a straight-quote pair that
    stays on one line, a backtick pair that may span lines, a display-math pair
    that closes on the nearest later double dollar, else inline math on one
    line. An opener with no closer is skipped, exactly like a failed
    alternation branch.

    Only a delimiter character can start a literal, so candidates come from one
    regex pass and the scan never walks ordinary text in Python. Closers come
    from memoised forward searches, which keeps the whole pass linear. Positions
    that fall inside an already matched literal are skipped.

    Cost of the guarantee, measured on this repo's library (6.45M characters in
    23k fields): 0.27s versus 0.04s for the former alternation, i.e. about 4ms
    per 100KB source document. The alternation needed 2.7s for 100k unpaired
    openers and grows quadratically; this scan needs 0.02s and grows linearly.
    """
    spans: list[LiteralSpan] = []
    search = _ForwardSearch(text)
    consumed = 0
    for opener in _LITERAL_OPENERS.finditer(text):
        index = opener.start()
        if index < consumed:
            continue
        char = text[index]
        end: int | None = None
        if char in _QUOTE_CLOSERS:
            end = search.at_or_after(_QUOTE_CLOSERS[char], index + 1)
        elif char == '"':
            end = _same_line(search, char, index + 1)
        elif char == '`':
            end = search.at_or_after(char, index + 1)
        elif char == '$':
            if text.startswith('$$', index):
                paired = search.at_or_after('$$', index + 2)
                if paired is not None:
                    end = paired + 1
            if end is None:
                end = _same_line(search, char, index + 1)
        if end is None:
            continue
        spans.append(LiteralSpan(index, end + 1, text[index:end + 1]))
        consumed = end + 1
    return spans


def _literal_spans(text: str) -> list[LiteralSpan]:
    matches = _scan_literals(text)
    for match in matches:
        value = match.text
        # A mismatched/repeated opening quote must not pair with a later
        # question's closing quote and hide all intervening explicit labels.
        # Balanced multiline quotations remain literal; do not repair source
        # punctuation or guess where an ambiguous quotation should end.
        if (value[0] in '“‘「『' and '\n' in value and value.count(value[0]) > 1
                and _NESTED_QUESTION.search(value)):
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