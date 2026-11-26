"""Split supported math delimiters without consuming escaped or unmatched text."""
import re

from .render_error import ExportRenderError


OPEN = re.compile(r'\$\$|\$|\\\(|\\\[')


def escaped(text, index):
    slashes = 0
    while index > 0 and text[index - 1] == '\\':
        slashes += 1
        index -= 1
    return bool(slashes % 2)


def math_spans(text):
    """Yield kind, start, end and delimiter width for complete math spans."""
    text = text or ''
    cursor = 0
    while match := OPEN.search(text, cursor):
        start = match.start()
        opening = match.group()
        cursor = match.end()
        if escaped(text, start):
            continue
        closing = {'$': '$', '$$': '$$', r'\(': r'\)', r'\[': r'\]'}[opening]
        display = opening in ('$$', r'\[')
        end = text.find(closing, cursor)
        while end >= 0 and (escaped(text, end) or (
                closing == '$' and (text[end:end + 2] == '$$' or text[end - 1:end] == '$'))):
            end = text.find(closing, end + len(closing))
        if end < 0 or (not display and '\n' in text[cursor:end]):
            continue
        cursor = end + len(closing)
        yield 'display' if display else 'math', start, cursor, len(opening)


def math_segments(text):
    text = text or ''
    last = 0
    for kind, start, end, width in math_spans(text):
        if start > last:
            yield 'text', text[last:start]
        formula = text[start + width:end - width]
        if '{{img:' in formula:
            raise ExportRenderError('formula_rendering')
        yield kind, formula
        last = end
    if last < len(text):
        yield 'text', text[last:]


def render_segments(text):
    """Top-level CJK prose/punctuation uses the document's CJK font.

    Keep scripts, fractions and commands atomic. This avoids substituting a
    missing mathematical-font glyph for a Chinese comma or logical prose.
    """
    for kind,value in math_segments(text):
        if kind=='text':
            yield kind,value;continue
        depth=0;positions=[]
        for match in re.finditer(r'\\.|[{}]|[\u3000-\u303f\u3400-\u9fff\uff01-\uff65]',value):
            token=match.group()
            if token=='{': depth+=1
            elif token=='}': depth-=1
            elif depth==0 and not token.startswith('\\'):
                positions.append(match.start())
            if depth<0: break
        if depth or not positions:
            yield kind,value;continue
        start=0
        for index in positions:
            if index>start: yield kind,value[start:index]
            yield 'text',value[index]
            start=index+1
        if start<len(value): yield kind,value[start:]
