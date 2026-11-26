"""预览期行级缺陷判据：与确认/草稿校验同一把尺子，不产生第二套标准。"""
import pytest

from app.services.preview_defects import (
    CHOICE_OPTIONS_MISSING, blocked_indices, import_blocked, question_defects, reason,
)


def choice(options, qtype=1):
    return {"type": qtype, "options": options, "answer": "A", "content_full": "题干"}


def test_choice_without_options_is_flagged_blocked():
    assert question_defects(choice(None)) == [CHOICE_OPTIONS_MISSING]
    assert import_blocked(choice(None)) is True


def test_choice_with_four_options_is_clean():
    assert question_defects(choice(['A. 1', 'B. 2', 'C. 3', 'D. 4'])) == []
    assert import_blocked(choice(['A. 1', 'B. 2', 'C. 3', 'D. 4'])) is False


def test_fill_in_without_options_is_not_flagged():
    assert question_defects(choice(None, qtype=4)) == []
    assert question_defects(choice(None, qtype=5)) == []


def test_blank_option_is_flagged():
    assert question_defects(choice(['A. 1', 'B.  ', 'C. 3', 'D. 4'])) == [CHOICE_OPTIONS_MISSING]


def test_single_option_choice_is_flagged():
    assert question_defects(choice(['A. 1'])) == [CHOICE_OPTIONS_MISSING]


def test_more_than_eight_options_is_flagged():
    assert question_defects(choice([f'{chr(65 + i)}. x' for i in range(9)])) == [
        CHOICE_OPTIONS_MISSING]


def test_blocked_indices_are_one_based_and_sorted():
    rows = [choice(['A. 1', 'B. 2']), choice(None), choice(None, qtype=4), choice(['A. 1'])]
    assert blocked_indices(rows) == [2, 4]


def test_reason_names_the_defect_in_user_words():
    assert '选项' in reason([CHOICE_OPTIONS_MISSING])
    assert reason([]) == ''


def test_missing_options_field_is_treated_as_absent():
    assert question_defects({"type": 1, "answer": "A"}) == [CHOICE_OPTIONS_MISSING]


def test_non_list_options_are_flagged():
    assert question_defects({"type": 2, "options": "AB", "answer": "A"}) == [
        CHOICE_OPTIONS_MISSING]


def test_non_string_options_are_flagged():
    """确认路径要求选项是字符串（answer_format/QuestionCreate 同判），预览不得更松。"""
    assert question_defects({"type": 1, "options": [1, 2, 3], "answer": "A"}) == [
        CHOICE_OPTIONS_MISSING]


def test_numeric_string_type_is_validated_like_pydantic_lax_mode():
    """QuestionCreate 会把 '1' 宽松转成 1，预览判据必须同样识别它为选择题。"""
    assert question_defects({"type": "1", "options": None}) == [CHOICE_OPTIONS_MISSING]
    assert question_defects({"type": "1", "options": ["A. 1", "B. 2"]}) == []


def test_uncoercible_type_is_not_treated_as_choice():
    assert question_defects({"type": None, "options": None}) == []
    assert question_defects({"type": "单选", "options": None}) == []
