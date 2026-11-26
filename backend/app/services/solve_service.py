"""AI 解题服务 — 调用 LLM 为题目生成详细解答。"""
from __future__ import annotations

from app.services.llm_client import llm_client

SOLVE_SYSTEM_PROMPT = """你是一位经验丰富的教师。请对以下题目给出详细解答。

要求：
1. 先明确给出正确答案
2. 逐步展示推理过程或计算步骤
3. 选择题：解释每个选项为什么正确/错误
4. 填空题：展示完整的推导或计算过程
5. 简答题：给出完整的解答要点和逻辑链条
6. 判断题：说明判断依据
7. 涉及数学公式使用 KaTeX 语法：行内公式 $...$，独立行公式 $$
8. 用中文回答，语言清晰易懂，适合学生学习"""


class SolveService:
    """AI 解题服务 — 调用 LLM 生成分步解答。"""

    def __init__(self) -> None:
        self._client = llm_client

    @property
    def available(self) -> bool:
        """是否配置了 AI API Key。"""
        return self._client.available

    async def solve(
        self,
        content: str,
        question_type: int,
        options: list[str] | None = None,
        answer: str = "",
    ) -> str:
        """为一道题生成详细解答。

        Args:
            content: 题目内容
            question_type: 题型 (1-5)
            options: 选项列表（选择题）
            answer: 答案文本

        Returns:
            格式化的解答文本（含 KaTeX 标记）

        Raises:
            LLMError: AI网络/响应失败，由全局异常处理返回脱敏502。
        """
        prompt = self._build_prompt(content, question_type, options, answer)
        return await self._client.chat(
            prompt,
            system_prompt=SOLVE_SYSTEM_PROMPT,
            max_tokens=8192,
            temperature=0.3,
            timeout=90.0,
        )

    @staticmethod
    def _build_prompt(
        content: str,
        question_type: int,
        options: list[str] | None,
        answer: str,
    ) -> str:
        """根据题型构建解题提示。"""
        type_names = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}
        type_name = type_names.get(question_type, "未知题型")

        parts = [f"题型：{type_name}", f"题目内容：{content}"]

        if options and len(options) >= 2:
            opt_text = "\n".join(options)
            parts.append(f"选项：\n{opt_text}")

        if answer:
            parts.append(f"参考答案：{answer}")

        parts.append("\n请给出详细的解题过程。")
        return "\n".join(parts)
