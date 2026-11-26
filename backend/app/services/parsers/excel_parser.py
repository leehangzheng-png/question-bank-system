"""Excel 解析器 — openpyxl 读取，支持图片提取。

期望表头行（第1行）:
  type | 题型 | subject_id | 科目ID | difficulty | 难度 |
  content | 题目内容 | 题干 | options | 选项 |
  answer | 答案 | explanation | 解析 | 答案解析

图片通过 openpyxl 的 _images 属性提取，按锚定行匹配到对应题目。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from loguru import logger

from app.services.parsers.base_parser import BaseParser, ParseIssue, ParseResult, ParsedQuestion

try:
    import openpyxl
    from openpyxl.utils import get_column_letter
except ImportError:
    openpyxl = None  # type: ignore[assignment]


class ExcelParser(BaseParser):
    """Excel 文件解析器（仅 .xlsx）。

    第1行为表头，从第2行开始解析数据。
    图片按锚定行归属到对应的题目。
    """

    # 表头别名
    HEADER_ALIASES: dict[str, str] = {
        "type": "type|题型|题目类型|qtype",
        "subject_id": "subject_id|科目id|科目编号|subject",
        "difficulty": "difficulty|难度|level",
        "content": "content|题目内容|题干|question|题目",
        "options": "options|选项|choices",
        "answer": "answer|答案|正确答案|correct",
        "explanation": "explanation|解析|解释|答案解析|note",
    }

    def __init__(self, sheet_index: int = 0) -> None:
        """初始化 Excel 解析器。

        Args:
            sheet_index: 工作表索引（0-based）。
        """
        if openpyxl is None:
            raise ImportError("请安装 openpyxl: pip install openpyxl")
        self.sheet_index = sheet_index

    def parse(self, file_path: Path) -> list[ParsedQuestion]:
        """解析 Excel 文件。

        Args:
            file_path: Excel 文件路径。

        Returns:
            题目列表。
        """
        return self.parse_with_diagnostics(file_path).questions

    def parse_with_diagnostics(self, file_path: Path) -> ParseResult:
        """解析工作表并保留失败的物理行号。"""
        wb = openpyxl.load_workbook(file_path, data_only=True)
        try:
            ws = wb.worksheets[self.sheet_index]

            # 读取表头（第1行）
            headers = self._read_headers(ws)
            if not headers:
                return ParseResult()
            if "content" not in headers:
                raise ValueError("Excel 表头缺少题目内容列")

            result = ParseResult()
            for row_idx in range(2, ws.max_row + 1):
                values = self._read_row_values(ws, row_idx, len(headers))
                if not any(values):
                    continue
                try:
                    q = self._row_to_question(headers, values, row_idx)
                    if q and q.content:
                        result.questions.append(q)
                    else:
                        result.errors.append(ParseIssue(row_idx, "题目内容为空"))
                except Exception as exc:
                    logger.warning("Excel 第 {} 行解析失败: {}", row_idx, exc)
                    result.errors.append(ParseIssue(row_idx, f"字段校验失败：{exc}"))

            # 图片归属另由 IMP-09 追踪；不把图片读取异常伪装成行级内容错误。
            try:
                images = self._extract_images(ws)
                self._attach_images(result.questions, images)
            except Exception as exc:
                logger.warning("Excel 图片提取失败: {}", exc)

            return result
        finally:
            wb.close()

    # ----------------------------------------------------------------
    # 内部方法
    # ----------------------------------------------------------------

    def _read_headers(self, ws) -> list[str]:
        """读取第1行表头，建立标准化列名列表。

        Args:
            ws: openpyxl 工作表。

        Returns:
            标准化列名列表，与列序对应。
        """
        raw_headers: list[str] = []
        for col in range(1, ws.max_column + 1):
            cell = ws.cell(row=1, column=col)
            val = str(cell.value).strip() if cell.value is not None else ""
            raw_headers.append(val)

        if not any(raw_headers):
            return []

        # 映射为标准名
        mapped: list[str] = []
        for h in raw_headers:
            h_lower = h.lower()
            found = False
            for std_name, aliases in self.HEADER_ALIASES.items():
                for alias in aliases.split("|"):
                    if alias.strip().lower() == h_lower:
                        mapped.append(std_name)
                        found = True
                        break
                if found:
                    break
            if not found:
                mapped.append("")  # 未识别的列

        return mapped

    def _read_row_values(self, ws, row: int, col_count: int) -> list[str]:
        """读取一行的所有列值。

        Args:
            ws: 工作表。
            row: 行号 (1-based)。
            col_count: 列数。

        Returns:
            字符串值列表。
        """
        values: list[str] = []
        for col in range(1, col_count + 1):
            cell = ws.cell(row=row, column=col)
            val = str(cell.value).strip() if cell.value is not None else ""
            values.append(val)
        return values

    def _row_to_question(
        self,
        headers: list[str],
        values: list[str],
        row_index: int,
    ) -> ParsedQuestion | None:
        """将一行数据转为 ParsedQuestion。

        Args:
            headers: 标准化表头列表。
            values: 该行各列值。
            row_index: 行号。

        Returns:
            ParsedQuestion 或 None。
        """
        data: dict[str, str] = {}
        for h, v in zip(headers, values):
            if h and h not in data:
                data[h] = v

        content = data.get("content", "")
        if not content:
            return None

        qtype = self.normalize_type(data.get("type", "1"))
        difficulty = self.normalize_difficulty(data.get("difficulty", "3"))

        raw_options = data.get("options", "")
        options: list[str] | None = None
        if raw_options:
            if "|" in raw_options:
                options = [o.strip() for o in raw_options.split("|") if o.strip()]
            elif "\n" in raw_options:
                options = [o.strip() for o in raw_options.split("\n") if o.strip()]
            else:
                options = [raw_options]

        answer = self.normalize_answer(data.get("answer", ""), qtype)
        explanation = data.get("explanation") or None

        raw_subject = data.get("subject_id", "")
        subject_id = self.parse_subject_id(raw_subject)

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

    # ----------------------------------------------------------------
    # 图片提取
    # ----------------------------------------------------------------

    def _extract_images(self, ws) -> dict[int, list[bytes]]:
        """提取工作表中的嵌入图片，按行号分组。

        openpyxl 的图片通过 ws._images 访问，
        每个图片的 anchor 包含行/列位置信息。

        Args:
            ws: 工作表。

        Returns:
            {行号: [图片字节数据列表]}。
        """
        row_images: dict[int, list[bytes]] = {}

        if not hasattr(ws, "_images"):
            return row_images

        for img in ws._images:
            try:
                # 获取锚定行
                anchor = img.anchor
                if hasattr(anchor, "_from"):
                    row = anchor._from.row + 1  # 0-based → 1-based
                elif hasattr(anchor, "row"):
                    row = anchor.row + 1
                else:
                    row = 0

                if row <= 1:  # 跳过表头行的图片
                    continue

                # 读取图片数据
                img_data = img._data()
                if img_data:
                    if row not in row_images:
                        row_images[row] = []
                    row_images[row].append(img_data)

            except Exception:
                continue

        return row_images

    def _attach_images(
        self,
        questions: list[ParsedQuestion],
        row_images: dict[int, list[bytes]],
    ) -> None:
        """将提取的图片附加到对应题目的 images 字段，
        并在 content 中插入 {{img:N}} 占位符。

        Args:
            questions: 题目列表（原地修改）。
            row_images: 行号到图片映射。
        """
        for q in questions:
            imgs = row_images.get(q.row_index, [])
            for img_data in imgs:
                idx = len(q.images)
                q.images.append(img_data)
                q.content += f"\n{{{{img:{idx}}}}}"
