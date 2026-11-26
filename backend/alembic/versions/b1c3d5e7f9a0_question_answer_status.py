"""Persist reference-answer availability and retain uncertain historical originals.

Classifier is frozen from the centralized answer contract at this revision.
Migration never invents an answer or asserts independent factual verification.
"""
from __future__ import annotations
import re
from typing import Any
from alembic import op
import sqlalchemy as sa

revision = 'b1c3d5e7f9a0'
down_revision = 'a0b2c4d6e8f0'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {c['name']: c for c in sa.inspect(bind).get_columns('questions')}
    # A partly modified schema requires an explicit audit rather than silent adoption.
    if 'answer_status' in columns or 'answer_review_original' in columns:
        raise RuntimeError('Existing answer review columns require manual schema audit')
    op.add_column('questions', sa.Column('answer_status', sa.String(12), nullable=False, server_default='unknown'))
    op.add_column('questions', sa.Column('answer_review_original', sa.JSON(), nullable=True))
    op.create_index('idx_questions_answer_status', 'questions', ['answer_status'])
    table = sa.table('questions', sa.column('id', sa.Integer()), sa.column('type', sa.Integer()),
        sa.column('options', sa.JSON()), sa.column('answer', sa.JSON()),
        sa.column('answer_status', sa.String(12)), sa.column('answer_review_original', sa.JSON()))
    # Keyset batches keep large historical upgrades bounded in memory.
    last_id = None
    while True:
        query = sa.select(table.c.id, table.c.type, table.c.options, table.c.answer)
        if last_id is not None:
            query = query.where(table.c.id > last_id)
        rows = bind.execute(query.order_by(table.c.id).limit(500)).all()
        if not rows:
            break
        for row in rows:
            status = answer_status_for_value(row.answer, row.type, row.options)
            values = {'answer_status': status}
            if status == 'unknown':
                values.update(answer=None, answer_review_original=row.answer)
            bind.execute(table.update().where(table.c.id == row.id).values(**values))
        last_id = rows[-1].id


def downgrade():
    raise RuntimeError('Downgrading would lose answer review state and historical originals')


# Frozen classification; future application changes cannot rewrite this migration.
_TRUE_VALUES = {"正确", "对", "是", "true", "yes", "t", "y", "√", "1", "a"}

_FALSE_VALUES = {"错误", "错", "否", "false", "no", "f", "n", "×", "0", "b"}

_LETTER_RE = re.compile(r"^[A-Ha-h]$")

_LETTER_PREFIX_RE = re.compile(r"^([A-Ha-h])\s*[.、)）]\s*(.*)$")

_LIST_SEPARATORS = re.compile(r"[,，、;；/]")

_UNKNOWN_ANSWERS = {"未知", "不确定", "无法确定", "无法判断", "无答案", "待确认", "待定", "unknown", "n/a", "na", "?"}

def to_bool(value: Any) -> bool | None:
    """把判断题答案的各种写法解析为 bool，无法解析返回 None。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    return None

def has_known_answer(answer: Any, qtype: int) -> bool:
    """Whether an answer is present and recognizable enough to publish.

    In particular, ``False`` is a valid judgment answer, while an empty
    judgment answer must never be converted to ``False``.
    """
    if qtype == 3:
        return to_bool(answer) is not None
    if answer is None or isinstance(answer, bool):
        return False
    if qtype == 2:
        tokens = _split_multi(answer)
        return bool(tokens) and all(token.strip().lower() not in _UNKNOWN_ANSWERS for token in tokens)
    if isinstance(answer, str):
        text = answer.strip()
        return bool(text) and text.lower() not in _UNKNOWN_ANSWERS
    if isinstance(answer, (list, tuple)):
        return any(
            value is not None and str(value).strip()
            and str(value).strip().lower() not in _UNKNOWN_ANSWERS
            for value in answer
        )
    return bool(str(answer).strip())

def _as_letter(token: str) -> str | None:
    """若 token 是单个选项字母则返回大写字母，否则 None。"""
    token = token.strip()
    if _LETTER_RE.match(token):
        return token.upper()
    return None

def _extract_leading_letter(token: str) -> tuple[str | None, str]:
    """从 "A. 文本" 形式的 token 中提取 (字母, 剩余文本)；无显式分隔符则不提取。"""
    m = _LETTER_PREFIX_RE.match(token.strip())
    if m:
        return m.group(1).upper(), m.group(2).strip()
    return None, token.strip()

def _split_multi(answer: Any) -> list[str]:
    """把多选答案归一为 token 列表（字母或文本）。"""
    if isinstance(answer, list):
        tokens = [str(x) for x in answer]
    else:
        tokens = _LIST_SEPARATORS.split(str(answer))
    result: list[str] = []
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        letter = _as_letter(token)
        if letter:
            result.append(letter)
            continue
        # 处理无分隔符的连续字母，如 "AC"
        if len(token) > 1 and all(_LETTER_RE.match(ch) for ch in token):
            result.extend(ch.upper() for ch in token)
            continue
        # "A. 文本" 前缀形式 → 只保留字母（指代该选项）
        letter, _rest = _extract_leading_letter(token)
        result.append(letter or token)
    return result

def normalize_answer_for_write(answer: Any, qtype: int) -> Any:
    """写入数据库前归一化答案格式（就地约定见模块 docstring）。"""
    if qtype == 3:
        parsed = to_bool(answer)
        return parsed if parsed is not None else answer

    if qtype == 1:
        if isinstance(answer, list):
            answer = answer[0] if answer else ""
        if not isinstance(answer, str):
            return answer
        text = answer.strip()
        if _LETTER_RE.match(text):
            return text.upper()
        letter, _rest = _extract_leading_letter(text)
        # "A. xxx" → 取字母指代选项；纯文本答案保留原文（兼容旧约定）
        return letter or text

    if qtype == 2:
        return _split_multi(answer)

    # 填空/简答
    if isinstance(answer, (list, tuple)):
        return ", ".join(str(x) for x in answer)
    return answer

def normalize_and_validate_answer_for_write(answer: Any, qtype: int, options: list[str] | None) -> Any:
    """Normalize via the shared format, then require choices to address real options."""
    if qtype == 1 and isinstance(answer, list) and len(answer) != 1:
        raise ValueError("单选题必须只有一个答案")
    if qtype == 2 and isinstance(answer, list) and any(
        not isinstance(token, str) or not token.strip() for token in answer
    ):
        raise ValueError("多选题答案必须为非空字符串项")
    if qtype in (4, 5) and isinstance(answer, (list, tuple)) and any(
        not isinstance(token, str) or not has_known_answer(token, qtype) for token in answer
    ):
        raise ValueError("文本答案数组必须只包含已知的非空文本")
    if qtype == 1:
        raw = answer[0] if isinstance(answer, list) and answer else answer
        if isinstance(raw, str):
            letter, remainder = _extract_leading_letter(raw)
            if letter and remainder:
                index = ord(letter) - ord("A")
                if index >= len(options or []) or remainder not in (
                    options[index].strip(), _extract_leading_letter(options[index])[1]
                ):
                    raise ValueError("单选答案前缀后的文本必须对应所选选项")
    normalized = normalize_answer_for_write(answer, qtype)
    if not has_known_answer(normalized, qtype):
        raise ValueError("答案缺失或无法识别，请补全答案")
    if qtype in (4, 5) and not isinstance(normalized, str):
        raise ValueError("填空或简答题答案必须为文本")
    if qtype in (1, 2):
        tokens = [normalized] if qtype == 1 else normalized
        if not isinstance(tokens, list) or not tokens:
            raise ValueError("选择题需要有效答案")
        mixed = qtype == 2 and any(_as_letter(token) for token in tokens) and not all(
            _as_letter(token) for token in tokens
        )
        indices: list[int] = []
        for token in tokens:
            if not isinstance(token, str) or not token.strip():
                raise ValueError("选择题需要有效答案")
            letter = _as_letter(token)
            if letter:
                index = ord(letter) - ord("A")
                if index >= len(options or []):
                    raise ValueError("答案超出选项范围")
            else:
                matches = [index for index, option in enumerate(options or [])
                           if token.strip() in (option.strip(), _extract_leading_letter(option)[1])]
                if not matches:
                    raise ValueError("答案无法对应当前选项")
                if mixed and len(matches) != 1:
                    raise ValueError("混合答案中的选项文本不唯一，请改用选项字母")
                index = matches[0]
            indices.append(index)
        if qtype == 2 and len(set(indices)) != len(indices):
            raise ValueError("多选答案不能重复引用同一选项")
        if mixed:
            return [chr(ord("A") + index) for index in indices]
    return normalized

def answer_status_for_value(answer: Any, qtype: int, options: Any = None) -> str:
    """Classify an accepted answer, never interpreting missing judgment as False.

    Confirmed means an accepted, structurally usable reference answer. It does
    not assert that an AI answer has been independently fact checked.
    """
    if qtype not in (1, 2, 3, 4, 5):
        return 'unknown'
    if qtype in (1, 2) and (not isinstance(options, list) or not 2 <= len(options) <= 8
            or any(not isinstance(option, str) or not option.strip() for option in options)):
        return 'unknown'
    try:
        normalize_and_validate_answer_for_write(answer, qtype, options)
    except (ValueError, TypeError):
        return 'unknown'
    return 'confirmed'
