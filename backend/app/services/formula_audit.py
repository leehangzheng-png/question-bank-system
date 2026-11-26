"""公式体检：找出「页面上会显示成原文」的公式字段。

为什么不能只靠 KaTeX：KaTeX 在浏览器里，后端拿不到。但用户真正踩到的两类问题
都不需要完整的 LaTeX 解析器就能判定：

1. **定界符没配对**（多打一个 `$`）：历史 #4351 的乱码就是这么来的，前端 `scanMath`
   会把找不到结束符的开界符当普通文本，于是整段公式显示成原文；
2. **命令后粘连字母**（`\angleECF`）：KaTeX 把 `angleECF` 当成一个未定义命令，整段回退原文。

再补两条便宜且不会误报的检查：空公式（`$ $`）、公式内花括号不配对。
判定规则与前端 `utils/mathText.ts` 的扫描器逐条对齐——体检说没问题的地方，页面才真的没问题。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

#: 常用 KaTeX 命令：只用来识别「已知命令 + 粘连字母」这一种形态，不求完备。
KNOWN_COMMANDS = frozenset('''
angle triangle frac sqrt alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa
lambda mu nu xi pi varpi rho varrho sigma varsigma tau upsilon phi varphi chi psi omega Gamma Delta
Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega cdot times div pm mp le leq ge geq ne neq approx sim
simeq cong equiv propto because therefore circ odot oplus otimes parallel perp in notin ni subset
subseteq subsetneq supset supseteq cup cap emptyset varnothing infty forall exists nexists mid nmid
rightarrow leftarrow leftrightarrow Rightarrow Leftarrow leftrightarrow mapsto to gets rightarrow
sum prod int iint oint lim log ln exp sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh
overline underline overrightarrow overleftarrow vec hat bar dot ddot widetilde widehat text textbf
textit mathrm mathbf mathit mathbb mathcal mathscr operatorname left right middle begin end quad
qquad cdots ldots vdots ddots dots prime ast star bullet degree angle perp backslash hline
max min sup inf det gcd lcm mod bmod pmod
'''.split())

ISSUE_LABELS = {
    'unclosed': '定界符没配对',
    'empty': '空公式',
    'braces': '花括号不配对',
    'glued': '命令后粘连字母',
    'delimiter': '伸缩括号无效',
}
FIELD_LABELS = {'content': '题干', 'option': '选项', 'explanation': '解析', 'answer': '答案'}

_SNIPPET = 110


@dataclass(frozen=True)
class Issue:
    question_id: int
    field_name: str
    field_label: str
    kind: str
    kind_label: str
    detail: str
    snippet: str


@dataclass
class AuditResult:
    scanned_questions: int = 0
    formula_questions: int = 0
    scanned_fields: int = 0
    issues: list[Issue] = field(default_factory=list)

    @property
    def by_kind(self) -> dict[str, int]:
        counts = {kind: 0 for kind in ISSUE_LABELS}
        for issue in self.issues:
            counts[issue.kind] = counts.get(issue.kind, 0) + 1
        return counts

    def summary(self) -> dict[str, Any]:
        return {
            'scanned_questions': self.scanned_questions,
            'formula_questions': self.formula_questions,
            'scanned_fields': self.scanned_fields,
            'issue_count': len(self.issues),
            'by_kind': self.by_kind,
        }


def is_escaped(text: str, index: int) -> bool:
    """前面是否有奇数个连续反斜杠。"""
    slashes = 0
    i = index - 1
    while i >= 0 and text[i] == '\\':
        slashes += 1
        i -= 1
    return slashes % 2 == 1


def _find_closing(text: str, start: int, closing: str) -> int:
    i = start
    while i < len(text):
        if closing == '$$':
            if text.startswith('$$', i):
                return i
            i += 1
            continue
        # 行内公式不跨行；显示公式 $$ / \[...\] 允许跨行（与前端一致）
        if closing != '\\]' and text[i] in ('\n', '\r'):
            return -1
        if closing == '$':
            if text[i] == '$' and not is_escaped(text, i):
                return i
            i += 1
            continue
        if text.startswith(closing, i):
            return i
        i += 1
    return -1


def scan(text: str) -> tuple[list[tuple[str, bool]], list[int]]:
    """返回 (公式片段, 未配对开界符位置)；片段为 (内容, 是否显示公式)。"""
    segments: list[tuple[str, bool]] = []
    unclosed: list[int] = []
    cursor = 0
    length = len(text)
    while cursor < length:
        start = cursor
        opening = closing = ''
        display = False
        if text[cursor] == '$' and not is_escaped(text, cursor):
            if text.startswith('$$', cursor):
                opening, closing, display = '$$', '$$', True
            else:
                opening, closing = '$', '$'
        elif text.startswith('\\(', cursor) and not is_escaped(text, cursor):
            opening, closing = '\\(', '\\)'
        elif text.startswith('\\[', cursor) and not is_escaped(text, cursor):
            opening, closing, display = '\\[', '\\]', True
        if not opening:
            cursor += 1
            continue
        content_start = start + len(opening)
        close_at = _find_closing(text, content_start, closing)
        if close_at < 0:
            # 一个手误不能吞掉后文：按普通文本继续扫
            unclosed.append(start)
            cursor = start + 1
            continue
        segments.append((text[content_start:close_at], display))
        cursor = close_at + len(closing)
    return segments, unclosed


def _snippet(text: str, index: int) -> str:
    start = max(0, index - 20)
    piece = text[start:start + _SNIPPET]
    return ('…' if start else '') + piece.replace('\n', ' ').strip() + ('…' if start + _SNIPPET < len(text) else '')


def _braces_balanced(formula: str) -> bool:
    depth = 0
    i = 0
    while i < len(formula):
        char = formula[i]
        if char == '\\':
            i += 2
            continue
        if char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


_COMMAND = re.compile(r'\\[A-Za-z]+')


def _invalid_scalable_delimiter(formula: str) -> bool:
    # KaTeX 忽略未转义的 % 到行尾；保留换行，避免注释两侧拼成新命令。
    visible = []
    cursor = 0
    while cursor < len(formula):
        if formula[cursor] == '\\':
            visible.append(formula[cursor:cursor + 2])
            cursor += 2
        elif formula[cursor] == '%':
            while cursor < len(formula) and formula[cursor] not in '\r\n':
                cursor += 1
        else:
            visible.append(formula[cursor])
            cursor += 1
    active = ''.join(visible)
    return any(not is_escaped(active, match.start()) for match in
               re.finditer(r'\\(?:left|right|middle)\s*[（）［］｛｝]', active))


def _glued_command(formula: str) -> str | None:
    """`\angleECF` 这种：命令名跑过了已知命令、后面还接着字母。"""
    for match in _COMMAND.finditer(formula):
        name = match.group()[1:]
        if name in KNOWN_COMMANDS:
            continue
        for cut in range(len(name) - 1, 2, -1):
            prefix = name[:cut]
            if prefix in KNOWN_COMMANDS:
                return f'\\{prefix} + {name[cut:]}'
    return None


def audit_text(text: str, *, question_id: int, field_name: str) -> list[Issue]:
    if not text or ('$' not in text and '\\(' not in text and '\\[' not in text):
        return []
    label = FIELD_LABELS.get(field_name, field_name)
    issues: list[Issue] = []

    def add(kind: str, detail: str, snippet: str) -> None:
        issues.append(Issue(question_id=question_id, field_name=field_name, field_label=label,
                            kind=kind, kind_label=ISSUE_LABELS[kind], detail=detail, snippet=snippet))

    segments, unclosed = scan(text)
    if unclosed:
        # 一个手误（比如多打一个 $）会连带后面那个 $ 也匹配不上，逐条报只会制造噪音：
        # 每段文本只报一条，并注明一共几个开界符没配上。
        detail = '开界符找不到结束符，整段会显示成原文' if len(unclosed) == 1 \
            else f'{len(unclosed)} 个开界符都没找到结束符，整段会显示成原文'
        add('unclosed', detail, _snippet(text, unclosed[0]))
    for formula, _display in segments:
        if not formula.strip():
            add('empty', '公式里没有内容', _snippet(text, text.find(formula) if formula in text else 0))
            continue
        if not _braces_balanced(formula):
            add('braces', '公式内 { 与 } 数量不一致', formula.strip()[:_SNIPPET])
        if _invalid_scalable_delimiter(formula):
            add('delimiter', r'\left / \right / \middle 后不能使用全角括号；圆括号用 ()，方括号用 []，花括号用 \{ 和 \}',
                formula.strip()[:_SNIPPET])
        glued = _glued_command(formula)
        if glued:
            add('glued', glued + '，KaTeX 会当成未定义命令', formula.strip()[:_SNIPPET])
    return issues


def _field_texts(question: Any) -> Iterable[tuple[str, str]]:
    if question.content:
        yield 'content', str(question.content)
    options = question.options or []
    if isinstance(options, list):
        for option in options:
            if isinstance(option, str) and option:
                yield 'option', option
    if question.explanation:
        yield 'explanation', str(question.explanation)
    answer = question.answer
    if isinstance(answer, str) and answer:
        yield 'answer', answer
    elif isinstance(answer, list):
        for item in answer:
            if isinstance(item, str) and item:
                yield 'answer', item


def audit_questions(rows: Iterable[Any]) -> AuditResult:
    result = AuditResult()
    for question in rows:
        result.scanned_questions += 1
        found: list[Issue] = []
        has_formula = False
        for field_name, text in _field_texts(question):
            result.scanned_fields += 1
            if '$' in text or '\\(' in text or '\\[' in text:
                has_formula = True
            found.extend(audit_text(text, question_id=question.id, field_name=field_name))
        if has_formula:
            result.formula_questions += 1
        result.issues.extend(found)
    return result


# ---------------------------------------------------------------
# 结果缓存：一次扫描几千道题要几百毫秒，翻页不该重扫
# ---------------------------------------------------------------
_CACHE: dict[tuple, tuple[float, AuditResult]] = {}
_CACHE_TTL = 120.0
_CACHE_MAX = 4


def cached(key: tuple) -> AuditResult | None:
    entry = _CACHE.get(key)
    if entry is None:
        return None
    stored_at, result = entry
    if time.monotonic() - stored_at > _CACHE_TTL:
        _CACHE.pop(key, None)
        return None
    return result


def remember(key: tuple, result: AuditResult) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        oldest = min(_CACHE.items(), key=lambda item: item[1][0])[0]
        _CACHE.pop(oldest, None)
    _CACHE[key] = (time.monotonic(), result)


def clear_cache() -> None:
    _CACHE.clear()
