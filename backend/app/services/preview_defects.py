"""预览期行级内容缺陷判据：把"确认时才知道"提前到"预览时就点名"。

判据与 `document_review.validate_edit` 共用本模块（后者已改为调用 `question_defects`），
预览响应、草稿快照、确认前置校验三处不再各写一份。写入层的 `schemas/question.py`
与 `exchange.py` 仍各自校验——那是纵深防御，不是第二套预览判据；本模块只保证
"预览说干净的行，确认不会再以笼统理由失败"，因此两条宽松点都已收紧：
选项必须是非空字符串，题型按 `QuestionCreate` 的 lax 语义识别（`'1'` 也是单选）。

缺陷不等于脏数据——确认路径本来就会拒绝缺选项的行，但报错笼统且整批中止；
这里把行号与原因显式交给使用者（以及 P3 的批量外壳），其余行不受牵连。
"""
from __future__ import annotations

import re

CHOICE_TYPES = (1, 2)
CHOICE_OPTIONS_MISSING = 'choice_options_missing'
OPTION_LABEL = re.compile(r'^\s*[A-H][.、．]\s*')

REASONS = {
    CHOICE_OPTIONS_MISSING: '缺少完整选项（选项可能是图片），请人工补全或跳过该题',
}


def _choice_type(value: object) -> int | None:
    """与 `QuestionCreate`（pydantic lax）一致地识别选择题：'1' 也是单选。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value in CHOICE_TYPES else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number in CHOICE_TYPES else None
    return None


def question_defects(question: dict) -> list[str]:
    """返回该预览行的内容级缺陷码；无缺陷返回空列表。"""
    if _choice_type(question.get('type')) is None:
        return []
    options = question.get('options')
    if not isinstance(options, list) or not 2 <= len(options) <= 8:
        return [CHOICE_OPTIONS_MISSING]
    if any(not isinstance(option, str) or not OPTION_LABEL.sub('', option).strip()
           for option in options):
        return [CHOICE_OPTIONS_MISSING]
    return []


def import_blocked(question: dict) -> bool:
    return bool(question_defects(question))


def blocked_indices(questions: list[dict]) -> list[int]:
    """1 基行号，与前端题序以及确认接口的 selected_indices 同义。"""
    return [index for index, question in enumerate(questions, 1)
            if import_blocked(question)]


def reason(codes: list[str]) -> str:
    return '；'.join(REASONS[code] for code in codes if code in REASONS)
