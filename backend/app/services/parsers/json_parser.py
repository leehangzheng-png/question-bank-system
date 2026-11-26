"""JSON 解析器 — 解析 JSON 数组格式的题目。

期望格式:
[
  {
    "type": 1,
    "subject_id": 3,
    "difficulty": 3,
    "content": "题目内容",
    "options": ["A. ...", "B. ..."],
    "answer": "B",
    "explanation": "解析"
  }
]
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from loguru import logger

from app.services.parsers.base_parser import BaseParser, ParseIssue, ParseResult, ParsedQuestion


class JsonParser(BaseParser):
    """JSON 文件解析器。

    支持：
      - 单个对象（自动包装为列表）
      - JSON 数组
      - JSONL（每行一个 JSON 对象）
    """

    def __init__(self, encoding: str = "utf-8") -> None:
        """初始化 JSON 解析器。

        Args:
            encoding: 文件编码。
        """
        self.encoding = encoding

    def parse(self, file_path: Path) -> list[ParsedQuestion]:
        """解析 JSON 文件。

        Args:
            file_path: JSON 文件路径。

        Returns:
            题目列表。
        """
        return self.parse_with_diagnostics(file_path).questions

    def parse_with_diagnostics(self, file_path: Path) -> ParseResult:
        """解析 JSON/JSONL，并保留失败项序号或 JSONL 原行号。"""
        raw = file_path.read_text(encoding=self.encoding)

        if not raw.strip():
            return ParseResult()

        # 尝试 JSON 数组
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            # 尝试 JSONL（每行一个 JSON）
            return self._parse_jsonl(raw)

        # 单个对象 → 包装为列表
        if isinstance(data, dict):
            data = [data]

        if not isinstance(data, list):
            raise ValueError("JSON 文件内容必须为数组或单个对象")

        result = ParseResult()
        for i, item in enumerate(data):
            if not isinstance(item, dict):
                result.errors.append(ParseIssue(i + 1, "JSON 题目必须为对象"))
                continue
            try:
                q = self._dict_to_question(item, i + 1)
                if q and q.content:
                    result.questions.append(q)
                else:
                    result.errors.append(ParseIssue(i + 1, "题目内容为空"))
            except Exception as exc:
                logger.warning("JSON 第 {} 项解析失败: {}", i + 1, exc)
                result.errors.append(ParseIssue(i + 1, f"字段校验失败：{exc}"))

        return result

    def _parse_jsonl(self, raw: str) -> ParseResult:
        """解析 JSONL 格式（每行一个 JSON 对象）。

        Args:
            raw: 文件原始文本。

        Returns:
            题目列表。
        """
        result = ParseResult()
        for i, line in enumerate(raw.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    q = self._dict_to_question(item, i + 1)
                    if q and q.content:
                        result.questions.append(q)
                    else:
                        result.errors.append(ParseIssue(i + 1, "题目内容为空"))
                else:
                    result.errors.append(ParseIssue(i + 1, "JSONL 题目必须为对象"))
            except json.JSONDecodeError:
                result.errors.append(ParseIssue(i + 1, "JSON 语法错误"))
            except Exception as exc:
                logger.warning("JSONL 第 {} 行解析失败: {}", i + 1, exc)
                result.errors.append(ParseIssue(i + 1, f"字段校验失败：{exc}"))
        return result

    def _dict_to_question(
        self, item: dict[str, Any], row_index: int
    ) -> ParsedQuestion | None:
        """将 JSON 对象转为 ParsedQuestion。

        Args:
            item: JSON 对象。
            row_index: 序号。

        Returns:
            ParsedQuestion 或 None。
        """
        qtype = self.normalize_type(item.get("type", 1))
        difficulty = self.normalize_difficulty(item.get("difficulty", 3))
        raw_content = item.get("content")
        if raw_content is None or raw_content == "":
            return None
        if not isinstance(raw_content, str):
            raise ValueError("题目内容必须为字符串")
        content = raw_content.strip()
        if not content:
            return None

        raw_options = item.get("options")
        options: list[str] | None = None
        if isinstance(raw_options, list):
            options = [str(o) for o in raw_options]
        elif isinstance(raw_options, str):
            options = [raw_options]

        answer = self.normalize_answer(item.get("answer", ""), qtype)
        explanation = item.get("explanation")
        if explanation:
            explanation = str(explanation)

        subject_id = self.parse_subject_id(item.get("subject_id"))

        return ParsedQuestion(
            type=qtype,
            subject_id=subject_id,
            difficulty=difficulty,
            content=content,
            options=options,
            answer=answer,
            explanation=explanation,
            row_index=row_index,
        )
