"""JSON 导出器 — 完整的 JSON 数组格式。

每个元素包含题目的所有字段，images 存图片相对路径数组。
"""

from __future__ import annotations

import json
import io
from typing import Any, BinaryIO, Iterable

ExportRow = dict[str, Any]


class JsonExporter:
    """JSON 导出器。"""

    TYPE_NAMES: dict[int, str] = {1: "单选", 2: "多选", 3: "判断", 4: "填空", 5: "简答"}
    DIFFICULTY_NAMES: dict[int, str] = {1: "容易", 2: "较易", 3: "中等", 4: "较难", 5: "困难"}

    def export(self, data: list[ExportRow]) -> bytes:
        """将题目导出为 JSON 字节流。

        Args:
            data: 导出数据列表。

        Returns:
            JSON 字节数据（UTF-8）。
        """
        output = io.BytesIO()
        self.export_to_file(data, output)
        return output.getvalue()

    def export_to_file(self, data: Iterable[ExportRow], target: BinaryIO) -> None:
        encoder = json.JSONEncoder(ensure_ascii=False, indent=2, default=str)
        target.write(b'[')
        first = True
        for item in data:
            target.write(b'\n' if first else b',\n')
            first = False
            row = {
                "id": item.get("id"),
                "type": self.TYPE_NAMES.get(item.get("type", 1), "单选"),
                "type_id": item.get("type", 1),
                "subject_name": item.get("subject_name", ""),
                "difficulty": self.DIFFICULTY_NAMES.get(item.get("difficulty", 3), "中等"),
                "difficulty_id": item.get("difficulty", 3),
                "content": item.get("content", ""),
                "options": item.get("options"),
                "answer": item.get("answer"),
                "explanation": item.get("explanation", ""),
                "tags": item.get("tags", []),
                "images": item.get("images", []),
                "image_count": item.get("image_count", 0),
            }
            for fragment in encoder.iterencode(row):
                target.write(fragment.encode('utf-8'))

        target.write(b'\n]' if not first else b']')
