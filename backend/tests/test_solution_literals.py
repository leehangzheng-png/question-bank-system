"""Literal scanning: same grammar as the old alternation, linear in input size."""
import random
import re
import time

import pytest

from app.exceptions import BadRequestError
from app.services.solution_sections import (
    LiteralSpan,
    _literal_spans,
    split_inline_choice_answer,
    split_solution_sections,
)

# The single alternation this module used before the scan went linear. Kept
# verbatim as the oracle: a differential test against the old grammar is much
# stronger than re-stating the new one.
_REFERENCE = re.compile(
    r'“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"\n]*"|`[^`]*`|\$\$[\s\S]*?\$\$|\$[^$\n]*\$'
)

_ALPHABET = ['“', '”', '‘', '’', '「', '」', '『', '』', '"', '`', '$', '\n', 'a', ' ', '(', ')']


def _reference_spans(text: str) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), m.group(0)) for m in _REFERENCE.finditer(text)]


def _spans(text: str) -> list[tuple[int, int, str]]:
    return [(span.start(), span.end(), span.text) for span in _literal_spans(text)]


@pytest.mark.parametrize('seed', range(6))
def test_scan_matches_the_old_alternation_on_random_sources(seed):
    rng = random.Random(20261201 + seed)
    for _ in range(120):
        length = rng.randrange(0, 40)
        source = ''.join(rng.choice(_ALPHABET) for _ in range(length))
        assert _spans(source) == _reference_spans(source), repr(source)


@pytest.mark.parametrize('source', [
    '',
    'plain text only',
    '“引用”',
    '“引用 without closer',
    '‘单引’',
    '「书名」和『篇名』',
    '"straight"',
    '"crosses\nline"',
    '"closed at end"',
    '`code`',
    '`code\nacross lines`',
    '$x$',
    '$x',
    '$$x$$',
    '$$x',
    '$$x$$$$y$$',
    '$$a$b$$',
    '价格$5 and $6',
    '$$\nspanning\ndisplay$$',
    '$\n$',
    '“a\n【题目 1】\nb“',
])
def test_scan_edge_cases(source):
    spans = _literal_spans(source)
    assert [(s.start(), s.end()) for s in spans] == [(m.start(), m.end()) for m in _REFERENCE.finditer(source)]
    for span in spans:
        assert isinstance(span, LiteralSpan)
        assert source[span.start():span.end()] == span.text


def test_display_math_binds_to_the_nearest_later_pair():
    spans = _literal_spans('$$a$$ $$b$$')
    assert [span.text for span in spans] == ['$$a$$', '$$b$$']


def test_unpaired_display_math_falls_back_to_inline_pair():
    spans = _literal_spans('$$a')
    assert [span.text for span in spans] == ['$$']


def test_unpaired_openers_never_swallow_the_tail():
    assert _literal_spans('“abc') == []
    assert _literal_spans('先“后') == []
    assert _spans('“a\n“b') == _reference_spans('“a\n“b')


@pytest.mark.parametrize('marker', ['题目', '例题', '例', '变式'])
def test_cross_question_quote_guard_still_rejects_every_marker(marker):
    source = '“前文\n“\n【{marker} 3】\n后”'.format(marker=marker)
    with pytest.raises(BadRequestError):
        _literal_spans(source)


def test_cross_question_guard_ignores_single_occurrence_quote():
    # One opening quote plus one closing quote is a balanced literal that merely
    # mentions a question marker; it must not be rejected.
    assert _spans('“\n【题目 3】\n”') == _reference_spans('“\n【题目 3】\n”')


def test_section_split_keeps_labels_inside_quoted_literals():
    source = '题干\n“参考答案：见附件”\n【答案】A\n【解析】依据'
    sections = split_solution_sections(source)
    assert sections.answer == 'A'
    assert sections.explanation == '依据'


def test_inline_choice_answer_ignores_answer_text_inside_literals():
    source = 'A. 1  B. 2  “答案：B”'
    assert split_inline_choice_answer(source) == (source, None)


def test_scan_does_not_rescan_the_tail_for_each_unpaired_opener():
    # 300k unpaired openers take 29.3s with the former alternation (measured on
    # CPython 3.12) because every opener rescans the rest of the input; the
    # 3s budget below is therefore a red test for that implementation and has
    # ~35x headroom for the linear scan (0.086s).
    cases = [
        ('“' * 300000, 0),
        ('"\n' * 30000, 0),
        ('$\n' * 30000, 0),
        ('`x' * 30000, 15000),
    ]
    for source, expected in cases:
        started = time.perf_counter()
        spans = _literal_spans(source)
        elapsed = time.perf_counter() - started
        assert len(spans) == expected, f'{source[:4]!r}... produced {len(spans)} spans'
        assert elapsed < 3.0, f'{source[:4]!r}... took {elapsed:.2f}s'
