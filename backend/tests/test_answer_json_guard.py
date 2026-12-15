"""写入侧答案兜底：历史数据里答案被 JSON 二次编码时要自愈。"""
from __future__ import annotations

import pytest

from app.services.answer_format import normalize_answer_for_write, unwrap_json_encoded

BACKSLASH = chr(92)


def test_unwrap_plain_letter():
    assert unwrap_json_encoded('"A"') == "A"


def test_unwrap_fraction_keeps_single_backslash():
    raw = '$' + BACKSLASH + 'frac{1}{2}$，答案'
    encoded = '"' + raw.replace(BACKSLASH, BACKSLASH * 2) + '"'
    assert unwrap_json_encoded(encoded) == raw


def test_plain_values_are_untouched():
    assert unwrap_json_encoded("A") == "A"
    assert unwrap_json_encoded('"A、B') == '"A、B'   # 不是合法 JSON 字符串
    assert unwrap_json_encoded(1) == 1
    assert unwrap_json_encoded(None) is None


@pytest.mark.parametrize("raw,expected", [('"C"', "C"), ('"A,B"', "A,B")])
def test_write_normalization_decodes_quotes(raw, expected):
    assert normalize_answer_for_write(raw, 1) == expected


def test_write_normalization_decodes_boolean_like_answers():
    assert normalize_answer_for_write('"对"', 3) is True
    assert normalize_answer_for_write('"错"', 3) is False


def test_write_normalization_keeps_multi_choice_order():
    assert normalize_answer_for_write('"A,C"', 2) == ["A", "C"]
