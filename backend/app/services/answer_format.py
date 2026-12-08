"""答案格式规范 — 写入归一化 + 宽容判分。

全库答案格式约定（写入时归一化）:
    type 1 单选: "A" 这样的选项字母，或旧数据的选项文本
    type 2 多选: ["A", "C"] 字母列表（接受 "A,C" / "A、C" / "AC" 等写法）
    type 3 判断: bool（True/False）
    type 4 填空: str（可用 | 或 ；分隔多个可接受答案）
    type 5 简答: str

历史数据中存在 "对"/"错误"、选项全文等旧格式，判分层做宽容匹配。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# 判断题的布尔同义词（大小写不敏感）
_TRUE_VALUES = {"正确", "对", "是", "true", "yes", "t", "y", "√", "1", "a"}
_FALSE_VALUES = {"错误", "错", "否", "false", "no", "f", "n", "×", "0", "b"}

# 选项字母（支持到 H）
_LETTER_RE = re.compile(r"^[A-Ha-h]$")

# "A." / "A、" / "A)" / "A）" 显式前缀（必须带分隔符，避免 "Apple" 误判）
_LETTER_PREFIX_RE = re.compile(r"^([A-Ha-h])\s*[.、)）]\s*(.*)$")

# 多选答案的合法分隔符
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


def unwrap_json_encoded(value: Any) -> Any:
    """把"被 JSON 再编码一次"的字符串还原成原文。

    历史导入曾经把答案文本当 JSON 字符串又序列化一次（库里存成 '"C"'
    或 '"$\\\\frac{1}{2}$"')，导致页面和导出显示多余引号、公式里的双反斜杠
    变成非法 LaTeX。写入侧这里做一次自愈，导出侧也有一层兜底。
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        return value
    try:
        decoded = json.loads(text)
    except Exception:
        return value
    return decoded if isinstance(decoded, str) else value


def normalize_answer_for_write(answer: Any, qtype: int) -> Any:
    """写入数据库前归一化答案格式（就地约定见模块 docstring）。"""
    unwrapped = unwrap_json_encoded(answer)
    if unwrapped is not answer and unwrapped != answer:
        logger.warning("answer contained a JSON-encoded string; decoded before write")
    answer = unwrapped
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


def judge_answer(qtype: int, correct: Any, user: Any, options: list[str] | None = None) -> bool:
    """宽容判分。

    兼容历史数据的多种答案格式：
    - 判断题：bool / "对" / "正确" / "T" 等同义词
    - 选择题：字母对字母；用户提交字母而库里是选项全文时，
      用 options 把用户字母映射为选项文本再比较
    - 填空题：correct 可用 | / ；分隔多个可接受答案，命中任意即正确
    - 简答题：忽略大小写与首尾空白
    """
    if user is None or not has_known_answer(correct, qtype):
        return False

    # 单选/判断
    if qtype in (1, 3):
        if qtype == 3:
            correct_bool = to_bool(correct)
            user_bool = to_bool(user)
            if correct_bool is not None and user_bool is not None:
                return correct_bool == user_bool
            return str(user).strip().lower() == str(correct).strip().lower()

        user_letter = _as_letter(str(user))
        correct_letter = _as_letter(str(correct))
        if user_letter and correct_letter:
            return user_letter == correct_letter
        if user_letter and options:
            # 库里存的是选项全文：用字母索引取选项文本比较
            idx = ord(user_letter) - ord("A")
            if 0 <= idx < len(options):
                option_text = str(options[idx]).strip()
                if option_text == str(correct).strip():
                    return True
                # 选项文本本身带 "A." 前缀的情况
                _, option_rest = _extract_leading_letter(option_text)
                return option_rest == str(correct).strip()
        return str(user).strip().upper() == str(correct).strip().upper()

    # 多选：比较集合
    if qtype == 2:
        user_tokens = _split_multi(user)
        correct_tokens = _split_multi(correct)
        if not user_tokens and not correct_tokens:
            return False
        return _multi_sets_match(user_tokens, correct_tokens, options)

    # 填空：支持多个可接受答案（仅限 | / ｜ / ；分隔，避免误拆 "3/4" 这类分数）
    if qtype == 4:
        user_text = str(user).strip().lower()
        if not user_text:
            return False
        alternatives = re.split(r"[|｜；]", str(correct))
        if len(alternatives) > 1:
            return any(user_text == alt.strip().lower() for alt in alternatives if alt.strip())
        return user_text == str(correct).strip().lower()

    # 简答
    if qtype == 5:
        return str(user).strip().lower() == str(correct).strip().lower()

    return str(user).strip() == str(correct).strip()


def _multi_sets_match(user_tokens: list[str], correct_tokens: list[str], options: list[str] | None) -> bool:
    """多选集合比较：字母直接比；用户字母在正确答案为选项全文时映射为文本。"""
    if set(user_tokens) == set(correct_tokens) and len(user_tokens) == len(correct_tokens):
        return True

    # 用户是字母、正确答案是文本（或混合）时的映射比较
    if options and all(_as_letter(t) for t in user_tokens):
        mapped: list[str] = []
        for token in user_tokens:
            letter = _as_letter(token) or token
            idx = ord(letter) - ord("A")
            if 0 <= idx < len(options):
                mapped.append(_option_key(options, idx, letter))
            else:
                mapped.append(letter)
        if set(mapped) == set(correct_tokens) and len(mapped) == len(correct_tokens):
            return True
    return False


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


def _option_key(options: list[str], idx: int, fallback: str) -> str:
    """取第 idx 个选项的比对键：优先裸字母（若正确答案也是字母约定），否则选项文本。"""
    if 0 <= idx < len(options):
        text = str(options[idx]).strip()
        letter, rest = _extract_leading_letter(text)
        if letter and not rest:
            return letter
        return rest or text or fallback
    return fallback