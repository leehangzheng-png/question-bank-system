"""导入解析器抽象基类。

定义 ParsedQuestion 数据结构与 BaseParser 接口。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any


@dataclass
class ParsedQuestion:
    """从文件解析出的题目中间表示。

    Attributes:
        type: 题型 (1-5)。
        subject_id: 科目 ID（可为 None，导入时用户选择）。
        difficulty: 难度。
        content: 题目内容（含 {{img:N}} 占位符）。
        options: 选项列表。
        answer: 答案。
        explanation: 解析。
        images: 原始图片字节数据列表。
        row_index: 在源文件中的行号/序号（用于预览定位）。
        uncertain: 答案是否不确定（如选项为图片）。
    """

    type: int
    subject_id: int | None
    difficulty: int = 3
    content: str = ""
    options: list[str] | None = None
    answer: Any = ""
    explanation: str | None = None
    images: list[bytes] = field(default_factory=list)
    row_index: int = 0
    uncertain: bool = False


@dataclass(frozen=True)
class ParseIssue:
    """源文件中的失败行；CSV/Excel/JSONL 为物理行，JSON 数组为项序号。"""

    row: int
    reason: str


@dataclass
class ParseResult:
    """保留有效题目和未能解析的源行，避免静默丢题。"""

    questions: list[ParsedQuestion] = field(default_factory=list)
    errors: list[ParseIssue] = field(default_factory=list)


class BaseParser(ABC):
    """解析器抽象基类。

    所有格式解析器必须实现 parse 方法。
    """

    @staticmethod
    def parse_subject_id(value: Any) -> int | None:
        """Missing source destinations may use the configured default; invalid ones cannot."""
        if value is None or value == "":
            return None
        if type(value) is int and value > 0:
            return value
        if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value.strip()):
            return int(value.strip())
        raise ValueError("科目 ID 必须为正整数")

    # 支持的题型名称映射（中文 → int）
    TYPE_MAP: dict[str, int] = {
        "单选": 1, "单选题": 1, "single": 1,
        "多选": 2, "多选题": 2, "multiple": 2,
        "判断": 3, "判断题": 3, "judge": 3,
        "填空": 4, "填空题": 4, "fill": 4,
        "简答": 5, "简答题": 5, "essay": 5,
    }

    # 难度名称映射
    DIFFICULTY_MAP: dict[str, int] = {
        "容易": 1, "较易": 2, "中等": 3, "较难": 4, "困难": 5,
        "easy": 1, "medium": 3, "hard": 5,
    }

    @abstractmethod
    def parse(self, file_path: Path) -> list[ParsedQuestion]:
        """解析文件，返回题目列表。

        Args:
            file_path: 源文件路径。

        Returns:
            解析出的题目列表。
        """
        ...

    def parse_with_diagnostics(self, file_path: Path) -> ParseResult:
        """兼容尚无逐行诊断的解析器。"""
        return ParseResult(questions=self.parse(file_path))

    @classmethod
    def normalize_type(cls, value: Any) -> int:
        """将各种格式的题型值标准化为 1-5 整数。

        Args:
            value: 原始题型值（可以是数字、中文名、英文名）。

        Returns:
            标准化后的题型编号。
        """
        if isinstance(value, int):
            if 1 <= value <= 5:
                return value
            return 1

        s = str(value).strip().lower()
        if s.isdigit():
            v = int(s)
            return v if 1 <= v <= 5 else 1
        return cls.TYPE_MAP.get(s, 1)

    @classmethod
    def normalize_difficulty(cls, value: Any) -> int:
        """将难度值标准化为 1-5 整数。

        Args:
            value: 原始难度值。

        Returns:
            标准化后的难度编号。
        """
        if isinstance(value, int):
            if 1 <= value <= 5:
                return value
            return 3

        s = str(value).strip().lower()
        if s.isdigit():
            v = int(s)
            return v if 1 <= v <= 5 else 3
        return cls.DIFFICULTY_MAP.get(s, 3)

    @classmethod
    def normalize_answer(cls, answer: Any, qtype: int) -> Any:
        """根据题型规范化答案格式（统一走 answer_format 规范）。

        Args:
            answer: 原始答案。
            qtype: 题型。

        Returns:
            规范化后的答案。
        """
        from app.services.answer_format import normalize_answer_for_write

        if answer is None or (isinstance(answer, str) and not answer.strip()):
            # 缺失答案：多选给空列表，其余给空字符串，配合 uncertain 由人工确认
            return [] if qtype == 2 else ""

        return normalize_answer_for_write(answer, qtype)
