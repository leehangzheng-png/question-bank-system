"""CSV 导出器 — 标准 CSV 格式。

输出列: 编号,题型,科目,难度,题目内容,选项,答案,解析,标签,图片数
"""

from __future__ import annotations

import csv
import io
from typing import Any, BinaryIO, Iterable

# 导出数据字典类型
ExportRow = dict[str, Any]


class CsvExporter:
    """CSV 导出器。"""

    TYPE_NAMES: dict[int, str] = {1: "单选", 2: "多选", 3: "判断", 4: "填空", 5: "简答"}
    DIFFICULTY_NAMES: dict[int, str] = {1: "容易", 2: "较易", 3: "中等", 4: "较难", 5: "困难"}

    def export(self, data: list[ExportRow]) -> bytes:
        """将题目数据导出为 CSV 文件字节流（UTF-8 BOM）。

        Args:
            data: 导出数据列表。

        Returns:
            CSV 文件字节数据。
        """
        output = io.BytesIO()
        self.export_to_file(data, output)
        return output.getvalue()

    def export_to_file(self, data: Iterable[ExportRow], target: BinaryIO) -> None:
        class Utf8Sink:
            def write(self, text):
                target.write(text.encode('utf-8'))
                return len(text)
        target.write(b'\xef\xbb\xbf')
        writer = csv.writer(Utf8Sink(), quoting=csv.QUOTE_ALL)

        # 表头
        writer.writerow(["编号", "题型", "科目", "难度", "题目内容", "选项", "答案", "解析", "标签", "图片数"])

        # 数据行
        for item in data:
            row = [
                item.get("id", ""),
                self.TYPE_NAMES.get(item.get("type", 1), "单选"),
                item.get("subject_name", ""),
                self.DIFFICULTY_NAMES.get(item.get("difficulty", 3), "中等"),
                item.get("content", ""),
                self._fmt_options(item.get("options")),
                self._fmt_answer(item.get("answer")),
                item.get("explanation", ""),
                "、".join(item.get("tags", [])),
                item.get("image_count", 0),
            ]
            writer.writerow(self._safe_text(value) for value in row)

    @staticmethod
    def _safe_text(value: Any) -> Any:
        """Protect spreadsheet-view CSV; JSON retains the original text.

        CSV has no string cell type. Prefix formula-like text with an
        apostrophe, including whitespace and locale-dependent fullwidth forms.
        Never mutate the source row or strip any original characters.
        """
        if not isinstance(value, str):
            return value
        stripped = value.lstrip()
        leading = value[:len(value) - len(stripped)]
        if (stripped.startswith(tuple("=+-@＝＋－＠"))
                or any(char in leading for char in "\t\r\n")):
            return "'" + value
        return value

    @staticmethod
    def _fmt_options(options: list[str] | None) -> str:
        if not options:
            return ""
        return " | ".join(options)

    @staticmethod
    def _fmt_answer(answer: Any) -> str:
        if answer is None:
            return ""
        if isinstance(answer, bool):
            return "正确" if answer else "错误"
        if isinstance(answer, list):
            return "、".join(str(a) for a in answer)
        return str(answer)
