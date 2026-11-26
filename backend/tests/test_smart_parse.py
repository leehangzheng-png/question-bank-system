"""智能解析服务测试 — 分块防漏题、截断抢救、漏题检测、启发式增强。"""

import json
import re

import pytest

from app.services.smart_parse_service import SmartParseService, _heuristic_parse
from app.exceptions import BadRequestError


svc = SmartParseService()


# ============================================================
# 分块：长文本不再静默截断
# ============================================================

def _make_long_text(n_questions: int) -> str:
    """构造超过单块上限的长文本。"""
    filler = "这是一段较长的题目描述内容，用于撑起文本长度。" * 30
    return "\n".join(
        f"{i}. 第{i}道题的题干：{filler}\n"
        f"A. 选项甲 B. 选项乙 C. 选项丙 D. 选项丁\n"
        f"答案：A\n"
        for i in range(1, n_questions + 1)
    )


def test_split_chunks_short_text_single_chunk():
    text = "1. 短题干\n答案：A"
    assert svc._split_chunks(text) == [text]


def test_split_chunks_long_text_no_loss():
    """分块后所有题目内容都被保留（不静默截断）。"""
    text = _make_long_text(30)  # 远超 12000 字符
    chunks = svc._split_chunks(text)
    assert len(chunks) > 1
    assert all(len(c) <= SmartParseService.CHUNK_LIMIT for c in chunks)
    joined = "\n".join(chunks)
    # 每道题的题干标记都必须出现在某个块里
    for i in range(1, 31):
        assert f"第{i}道题的题干" in joined
    # 无内容丢失（总字符量守恒，允许块间拼接换行差异）
    assert len(joined.replace("\n", "")) >= len(text.replace("\n", "")) - len(chunks)


def test_split_chunks_keeps_short_long_short_in_source_order():
    long_body = "长" * (SmartParseService.CHUNK_LIMIT + 17)
    text = f"1. 首题\n答案：甲\n2. {long_body}\n答案：乙\n3. 末题\n答案：丙"

    chunks = svc._split_chunks(text)
    joined = "\n".join(chunks)

    assert all(len(chunk) <= SmartParseService.CHUNK_LIMIT for chunk in chunks)
    assert joined.index("1. 首题") < joined.index("2. ") < joined.index("3. 末题")
    assert joined.count("1. 首题") == joined.count("3. 末题") == 1
    assert joined.count("长") == len(long_body)


def test_split_chunks_cap():
    """超过 MAX_CHUNKS 的部分被截断标记（由 parse 的 truncated 体现）。"""
    text = _make_long_text(200)
    chunks = svc._split_chunks(text)
    assert len(chunks) > SmartParseService.MAX_CHUNKS


def test_heuristic_retains_long_question_content():
    for length in (2500, 10000):
        content = "甲" * length
        questions = _heuristic_parse(f"1. {content}\n答案：已知")
        assert len(questions) == 1
        assert questions[0].content == content


def test_heuristic_does_not_use_short_answer_question_as_its_own_answer():
    questions = _heuristic_parse("1. 简答题：解释何为光合作用及其条件")
    assert len(questions) == 1
    assert questions[0].type == 5
    assert questions[0].answer == ""
    assert questions[0].uncertain is True


@pytest.mark.parametrize("qtype,missing", [(1, ""), (2, []), (3, ""), (4, None), (5, "")])
def test_ai_missing_answer_is_unknown_for_every_question_type(qtype, missing):
    raw = json.dumps([{"type": qtype, "content": "题干", "answer": missing, "uncertain": False}], ensure_ascii=False)
    question = svc._parse_response(raw)[0]
    assert question.answer == ""
    assert question.uncertain is True


def test_ai_explicit_false_judgment_answer_is_known():
    question = svc._parse_response('[{"type": 3, "content": "题干", "answer": false}]')[0]
    assert question.answer is False
    assert question.uncertain is False


def test_ai_unknown_text_marker_is_not_a_confirmed_answer():
    question = svc._parse_response('[{"type": 1, "content": "题干", "answer": "未知", "uncertain": false}]')[0]
    assert question.answer == ""
    assert question.uncertain is True


def test_ai_response_retains_long_question_content_and_separate_summary():
    for length in (2500, 10000):
        content = "乙" * length
        raw = json.dumps([{"type": 5, "content": content, "answer": "已知"}], ensure_ascii=False)
        questions = svc._parse_response(raw)
        assert questions[0].content == content
        preview = svc._to_dict(questions[0], 0)
        assert preview["content"] == content[:200]
        assert preview["content_full"] == content


def test_ai_chunk_budget_rejects_without_partial_llm_calls(monkeypatch):
    import asyncio

    parser = SmartParseService()
    parser.CHUNK_LIMIT = 40
    parser.MAX_CHUNKS = 2
    monkeypatch.setattr(SmartParseService, "_api_key", property(lambda self: "test-key"))

    async def unexpected_llm(_text):
        pytest.fail("超预算输入不应调用 AI 或返回部分预览")

    monkeypatch.setattr(parser, "_call_llm", unexpected_llm)
    text = "\n".join(f"{number}. {'题' * 25}" for number in range(1, 5))
    with pytest.raises(BadRequestError, match="分段|上限"):
        asyncio.run(parser.parse(text))


def test_ai_rejects_single_question_larger_than_one_chunk(monkeypatch):
    import asyncio

    parser = SmartParseService()
    monkeypatch.setattr(SmartParseService, "_api_key", property(lambda self: "test-key"))

    async def unexpected_llm(_text):
        pytest.fail("不应把一道超长题拆成独立题目调用 AI")

    monkeypatch.setattr(parser, "_call_llm", unexpected_llm)
    with pytest.raises(BadRequestError, match="单题|分段"):
        asyncio.run(parser.parse("1. " + "题" * (SmartParseService.CHUNK_LIMIT + 1)))


def test_truncated_ai_output_for_one_long_question_falls_back_to_full_source(monkeypatch):
    import asyncio

    parser = SmartParseService()
    monkeypatch.setattr(SmartParseService, "_api_key", property(lambda self: "test-key"))

    async def truncated_llm(_chunk_text):
        return '[{"type": 5, "content": "未闭合的 AI 输出", "answer": "已知"'

    monkeypatch.setattr(parser, "_call_llm", truncated_llm)
    content = "甲" * 10000
    result = asyncio.run(parser.parse(f"1. {content}\n答案：已知"))

    assert result["total_count"] == 1
    assert result["questions"][0]["content_full"] == content
    assert "降级" in result["warning"]


def test_partial_ai_output_for_two_questions_falls_back_to_source(monkeypatch):
    import asyncio

    parser = SmartParseService()
    monkeypatch.setattr(SmartParseService, "_api_key", property(lambda self: "test-key"))

    async def partial_llm(_chunk_text):
        return json.dumps([{"type": 5, "content": "第一题", "answer": "甲"}], ensure_ascii=False)

    monkeypatch.setattr(parser, "_call_llm", partial_llm)
    result = asyncio.run(parser.parse("1. 第一题正文\n答案：甲\n2. 第二题正文\n答案：乙"))

    assert result["total_count"] == 2
    assert [question["content_full"] for question in result["questions"]] == ["第一题正文", "第二题正文"]
    assert "降级" in result["warning"]


# ============================================================
# 漏题检测
# ============================================================

def test_count_expected_line_numbers():
    text = "1. 甲\n答案：A\n2. 乙\n答案：B\n3. 丙\n答案：C"
    assert svc._count_expected(text) == 3


def test_count_expected_diyuti_format():
    text = "第1题 甲\n答案：A\n第 2 题 乙\n答案：B"
    assert svc._count_expected(text) == 2


def test_count_expected_ignores_inline_numbers():
    """非行首的数字（如答案里的 42）不计入题号。"""
    text = "1. 光速是多少\n答案：42"
    assert svc._count_expected(text) == 1


def test_build_warning_missing_questions():
    warning = svc._build_warning(expected=5, parsed=3, truncated=False, chunks_parsed=1, chunks_total=1)
    assert "5" in warning and "3" in warning


def test_build_warning_truncated():
    warning = svc._build_warning(expected=10, parsed=10, truncated=True, chunks_parsed=8, chunks_total=11)
    assert "8/11" in warning


def test_build_warning_none_when_match():
    assert svc._build_warning(expected=3, parsed=3, truncated=False, chunks_parsed=1, chunks_total=1) == ""


def test_parse_heuristic_reports_expected_count():
    """parse携带expected_count，并明确说明未配置AI时使用规则识别。"""
    import asyncio

    text = "1. 1+1=?\n答案：2\n2. 天是蓝的\n答案：对\n3. 首都是____\n答案：北京"
    result = asyncio.run(svc.parse(text))
    assert result["expected_count"] == 3
    assert result["total_count"] == 3
    assert "未配置AI" in result["warning"]
    assert result["mode"] == "heuristic"


def test_parse_long_text_chunks_merged(monkeypatch):
    """AI 路径：长文本分块后逐块解析并合并，题目数量完整。"""
    import asyncio

    calls: list[str] = []

    async def fake_llm(self, chunk_text):
        calls.append(chunk_text)
        # 模拟 AI：块内每个行首题号各返回一道题
        items = []
        for line in chunk_text.splitlines():
            m = re.match(r"\s*(\d{1,3})\.", line)
            if m:
                items.append({
                    "type": 1, "difficulty": 3,
                    "content": f"第{m.group(1)}道题的题干", "answer": "A",
                })
        return json.dumps(items, ensure_ascii=False)

    monkeypatch.setattr(SmartParseService, "_call_llm", fake_llm)
    monkeypatch.setattr(SmartParseService, "_api_key", property(lambda self: "test-key"))

    text = _make_long_text(30)
    result = asyncio.run(svc.parse(text))

    assert len(calls) == len(svc._split_chunks(text))
    assert result["total_count"] == 30
    # 30 道题内容全部出现（合并无丢失）
    contents = " ".join(q["content_full"] for q in result["questions"])
    for i in range(1, 31):
        assert f"第{i}道题的题干" in contents


def test_parse_keeps_short_long_short_question_order_across_chunks(monkeypatch):
    import asyncio

    parser = SmartParseService()
    monkeypatch.setattr(SmartParseService, "_api_key", property(lambda self: "test-key"))

    async def fake_llm(chunk_text):
        items = [
            {"type": 5, "content": body, "answer": "已知"}
            for _number, body in re.findall(r"(?m)^(\d+)\. ([^\n]+)", chunk_text)
        ]
        return json.dumps(items, ensure_ascii=False)

    monkeypatch.setattr(parser, "_call_llm", fake_llm)
    first, middle, last = "首" * 1100, "中" * 10000, "末" * 1100
    source = f"1. {first}\n2. {middle}\n3. {last}"

    result = asyncio.run(parser.parse(source))

    assert len(parser._split_chunks(source)) > 1
    assert result["total_count"] == 3
    assert [question["content_full"] for question in result["questions"]] == [first, middle, last]


# ============================================================
# 截断 JSON 抢救
# ============================================================

def test_parse_response_rescues_truncated_json():
    """AI 输出被 max_tokens 截断时，挽救已完整的题目而不是整批丢弃。"""
    raw = (
        '[{"type": 1, "difficulty": 3, "content": "第一题", "answer": "A"},'
        ' {"type": 1, "difficulty": 3, "content": "第二题", "ans'
    )
    questions = svc._parse_response(raw)
    assert len(questions) == 1
    assert questions[0].content == "第一题"


def test_parse_response_survives_markdown_fence():
    raw = '```json\n[{"type": 3, "difficulty": 2, "content": "判断题干", "answer": true}]\n```'
    questions = svc._parse_response(raw)
    assert len(questions) == 1
    assert questions[0].answer is True


# ============================================================
# 启发式解析增强
# ============================================================

def test_heuristic_diyuti_format():
    text = (
        "第1题 下列哪个是偶数？\nA. 1 B. 2 C. 3 D. 4\n答案：B\n"
        "第2题 判断题：地球绕太阳转。\n答案：对"
    )
    questions = _heuristic_parse(text)
    assert len(questions) == 2
    assert questions[0].type == 1
    assert questions[1].type == 3


def test_heuristic_skips_section_titles():
    text = (
        "一、单选题（共 20 分）\n"
        "1. 1+1=?\nA. 1 B. 2 C. 3 D. 4\n答案：B\n"
        "二、多选题\n"
        "2. 选偶数\nA. 1 B. 2 C. 3 D. 4\n答案：B,D"
    )
    questions = _heuristic_parse(text)
    assert len(questions) == 2
    assert all("题（共" not in q.content for q in questions)


@pytest.mark.parametrize("source", [
    "$x^2$",
    "$90°$",
    "$$x^2 + 90°$$",
    r"\(x^2 + 90°\)",
    r"\[x^2 + 90°\]",
    "$（x−1）^2$",
])
def test_math_preprocessor_preserves_existing_math_verbatim(source):
    assert svc._clean_text(source) == source


def test_math_preprocessor_only_wraps_plain_text_around_existing_math():
    source = r"价格 \$5；$x^2$，$$90°$$，角度90°，求x²"
    expected = r"价格 \$5；$x^2$，$$90°$$，角度$90^\circ$，求$x^2$"
    assert svc._clean_text(source) == expected


def test_math_preprocessor_preserves_unclosed_math_tail():
    source = "已知90°，但这里有未闭合 $x^2 与 30°"
    assert svc._clean_text(source) == "已知$90^\\circ$，但这里有未闭合 $x^2 与 30°"


def test_math_preprocessor_is_idempotent_for_mixed_delimiters():
    source = r"已知 $x^2$、$$90°$$、\(a^2\)、\[b^2\]；价格 \$5，求 30° 与 x²"
    once = svc._clean_text(source)
    assert svc._clean_text(once) == once


@pytest.mark.parametrize("source", [r"\sin A", r"\x²", r"\90°", r"\π"])
def test_math_preprocessor_does_not_wrap_after_literal_backslash(source):
    assert svc._clean_text(source) == source
    assert svc._clean_text(svc._clean_text(source)) == source
