"""Excel 导出器 — 使用 openpyxl write_only 生成 .xlsx 文件。

输出列: 编号|题型|科目|难度|题目内容|选项|答案|解析|标签|图片数
"""

from __future__ import annotations

import io
from typing import Any, BinaryIO, Iterable

# 导出数据字典类型: {id, type, subject_name, difficulty, content, options, answer, explanation, tags, images, image_count}
ExportRow = dict[str, Any]


class ExcelExporter:
    """Excel (.xlsx) 导出器。"""

    TYPE_NAMES: dict[int, str] = {1: "单选", 2: "多选", 3: "判断", 4: "填空", 5: "简答"}
    DIFFICULTY_NAMES: dict[int, str] = {1: "容易", 2: "较易", 3: "中等", 4: "较难", 5: "困难"}

    def export(self, data: list[ExportRow]) -> bytes:
        """将题目数据导出为 Excel 文件字节流。

        Args:
            data: 导出数据列表。

        Returns:
            xlsx 文件字节数据。
        """
        output = io.BytesIO()
        self.export_to_file(data, output)
        return output.getvalue()

    def export_to_file(self, data: Iterable[ExportRow], target: BinaryIO) -> None:
        try:
            import openpyxl
            from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
            from openpyxl.utils import get_column_letter
            from openpyxl.cell import WriteOnlyCell
        except ImportError:
            raise ImportError("请安装 openpyxl: pip install openpyxl")

        wb = openpyxl.Workbook(write_only=True)
        ws = wb.create_sheet("题库导出")
        for col_idx, width in enumerate([8, 8, 12, 8, 50, 35, 20, 40, 20, 8], start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = width
        ws.freeze_panes = "A2"

        # 表头样式
        header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        header_font_white = Font(name="微软雅黑", bold=True, size=11, color="FFFFFF")
        thin_border = Border(
            left=Side(style="thin"),
            right=Side(style="thin"),
            top=Side(style="thin"),
            bottom=Side(style="thin"),
        )
        wrap_alignment = Alignment(wrap_text=True, vertical="top")

        # 表头
        headers = ["编号", "题型", "科目", "难度", "题目内容", "选项", "答案", "解析", "标签", "图片数"]
        header_cells = []
        for header in headers:
            cell = WriteOnlyCell(ws, value=header)
            cell.font = header_font_white
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = thin_border
            header_cells.append(cell)
        ws.append(header_cells)

        # 数据行
        for item in data:
            row_data = [
                item.get("id", ""),
                self.TYPE_NAMES.get(item.get("type", 1), "单选"),
                item.get("subject_name", ""),
                self.DIFFICULTY_NAMES.get(item.get("difficulty", 3), "中等"),
                item.get("content", ""),
                self._format_options(item.get("options")),
                self._format_answer(item.get("answer")),
                item.get("explanation", ""),
                "、".join(item.get("tags", [])),
                item.get("image_count", 0),
            ]
            cells = []
            for value in row_data:
                cell = WriteOnlyCell(ws, value=value)
                # Untrusted text must never become an OOXML formula.
                if isinstance(value, str):
                    cell.data_type = "s"
                cell.font = Font(name="微软雅黑", size=10)
                cell.alignment = wrap_alignment
                cell.border = thin_border
                cells.append(cell)
            ws.append(cells)
        wb.save(target)
        wb.close()

    @staticmethod
    def _format_options(options: list[str] | None) -> str:
        """格式化选项为字符串（竖线分隔）。"""
        if not options:
            return ""
        return " | ".join(options)

    @staticmethod
    def _format_answer(answer: Any) -> str:
        """格式化答案为字符串。"""
        if answer is None:
            return ""
        if isinstance(answer, bool):
            return "正确" if answer else "错误"
        if isinstance(answer, list):
            return "、".join(str(a) for a in answer)
        return str(answer)
