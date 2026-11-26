"""预览行的可入库性判定与独立题号计数（P3 Task 4）。

行级判据**只有一个来源**：`preview_defects.question_defects`（与草稿校验、确认前置
校验同一把尺子）+ `answer_format.has_known_answer` + 预览行的 `uncertain`。
批次不得再写一份"看起来能入库"的判断——P2 复审已经证明两处判据不一致会直接把
"预览说干净、确认才失败"的坑搬回产品。

`numbering_markers` 是**纯观测**计数器：用与切题规则无关的字面扫描统计原文里的
题号标记，用来暴露"字面题号数 ≠ 产品切块数"的件（可能被静默并题），
不参与任何导入判据，也不改变任何拒绝理由。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.answer_format import has_known_answer
from app.services.preview_defects import question_defects

CODE_OK = 'ok'
CODE_OPTIONS_MISSING = 'choice_options_missing'
CODE_ANSWER_UNKNOWN = 'answer_unknown'
CODE_UNCERTAIN = 'uncertain'

# 字面题号标记：显式【题目N】/【例N】/【变式N】、第N题、行首数字题号。
# 刻意不含带圈与（1）（2）子问——它们是本次 P2 歧义的来源，计入只会污染观测值。
MARKER_PATTERNS = (
    re.compile(r'(?m)^[ \t]*【\s*(?:题目|例题?|变式)\s*\d'),
    re.compile(r'(?m)^[ \t]*第\s*\d{1,4}\s*题'),
    re.compile(r'(?m)^[ \t]*[1-9]\d{0,3}\s*[.．、)）](?!\d)'),
)


@dataclass(frozen=True)
class RowDecision:
    index: int
    importable: bool
    code: str


def row_decisions(questions: list[dict], *, allow_unknown: bool = False) -> list[RowDecision]:
    """逐行给出可入库性与原因码，顺序即预览行序（1 基）。

    `allow_unknown=True` 只放行"答案未知"这一类（落 answer_status=unknown 的待补题，
    供审核页补答案）；缺选项与需人工核验的行照旧挡住——那两类放进来是内容缺陷，
    不是待补答案。
    """
    decisions: list[RowDecision] = []
    for index, question in enumerate(questions, 1):
        defects = question_defects(question)
        if defects:
            decisions.append(RowDecision(index, False, defects[0]))
        elif not has_known_answer(question.get('answer'), question.get('type')):
            if allow_unknown:
                decisions.append(RowDecision(index, True, CODE_ANSWER_UNKNOWN))
            else:
                decisions.append(RowDecision(index, False, CODE_ANSWER_UNKNOWN))
        elif question.get('uncertain'):
            decisions.append(RowDecision(index, False, CODE_UNCERTAIN))
        else:
            decisions.append(RowDecision(index, True, CODE_OK))
    return decisions


def numbering_markers(text: str) -> int:
    """独立于切题规则的字面题号标记计数（观测用）。"""
    if not text:
        return 0
    return sum(len(pattern.findall(text)) for pattern in MARKER_PATTERNS)
