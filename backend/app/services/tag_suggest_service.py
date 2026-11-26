"""AI 知识点提炼服务 — 分析题目，建议标签、科目、难度。"""
from __future__ import annotations

import json
from pydantic import ValidationError

from app.exceptions import BadRequestError
from app.schemas.analysis import AnalysisSuggestion
from app.services.llm_client import LLMError, llm_client

ANALYZE_PROMPT = """你是一个教育领域的知识分析专家。分析以下题目，提取知识点并建议分类。

返回严格 JSON 格式（不要 Markdown 代码块）：
{
  "knowledge_points": ["知识点1", "知识点2", "知识点3"],
  "suggested_tags": ["标签1", "标签2"],
  "suggested_subject": "科目名",
  "difficulty_assessment": 3
}

规则：
- knowledge_points: 3-5个核心知识点关键词（中文，简洁）
- suggested_tags: 2-4个适合作为标签的关键词
- suggested_subject: 最适合的科目/学科分类（如"数学/代数"、"物理/力学"）
- difficulty_assessment: 1-5难度评估（1=极易, 5=极难）
"""


class TagSuggestService:
    """AI 知识点分析服务。"""

    def __init__(self) -> None:
        self._client = llm_client

    @property
    def available(self) -> bool:
        """是否配置了 AI API Key。"""
        return self._client.available

    async def analyze(self, content: str, qtype: int, options: list[str] | None = None) -> dict:
        """分析单道题目，返回知识点和分类建议。

        Returns:
            {
                "knowledge_points": [...],
                "suggested_tags": [...],
                "suggested_subject": "...",
                "difficulty_assessment": N
            }
            未配置返回400；网络或结构错误抛出脱敏LLMError(502)。
        """
        if not self._client.available:
            raise BadRequestError("未配置 AI_API_KEY，无法使用 AI 分析功能")

        type_names = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}
        prompt = f"题型：{type_names.get(qtype, '未知')}\n题目：{content}"
        if options:
            prompt += f"\n选项：{' | '.join(options)}"

        raw = await self._client.chat(
            prompt, system_prompt=ANALYZE_PROMPT,
            max_tokens=1024, temperature=0, timeout=60.0,
        )
        return self._parse(raw)

    @staticmethod
    def _parse(raw: str) -> dict:
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate JSON key")
                result[key] = value
            return result

        def invalid_constant(_value):
            raise ValueError("nonfinite JSON number")

        try:
            if not isinstance(raw, str) or len(raw.encode("utf-8")) > 65536:
                raise ValueError("output budget")
            data = json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_constant)
            return AnalysisSuggestion.model_validate(data).model_dump()
        except (ValueError, TypeError, ValidationError, RecursionError):
            raise LLMError("AI 分析输出不符合结构契约，请重新分析") from None
