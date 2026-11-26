"""Word 导出器 — python-docx 创建 .docx 文件。

- 每题一个标题段落 + 选项 + 答案 + 解析
- 图片嵌入：遍历 images 字段，用 add_picture() 插入真实图片
- 占位符 {{img:N}} 替换为实际图片
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, BinaryIO, Iterable

from app.services.asset_paths import existing_image_path
from app.services.exporters.render_error import ExportRenderError
from app.services.exporters.math_layout import MathRenderer
from app.services.exporters.field_images import word_field, has_markers, labelled_option

ExportRow = dict[str, Any]


class WordExporter:
    """Word (.docx) 导出器。"""

    TYPE_NAMES: dict[int, str] = {1: "单选", 2: "多选", 3: "判断", 4: "填空", 5: "简答"}
    DIFFICULTY_NAMES: dict[int, str] = {1: "容易", 2: "较易", 3: "中等", 4: "较难", 5: "困难"}

    def __init__(self, upload_dir: str | Path = "uploads", *, strict: bool = False) -> None:
        """初始化 Word 导出器。

        Args:
            upload_dir: 上传文件根目录，用于查找嵌入图片。
        """
        self.upload_dir = Path(upload_dir)
        self.strict = strict

    def export(self, data: list[ExportRow]) -> bytes:
        output = io.BytesIO()
        self.export_to_file(data, output)
        return output.getvalue()

    def export_to_file(self, data: Iterable[ExportRow], target: BinaryIO) -> None:
        """将题目数据导出为 Word 文件字节流。

        Args:
            data: 导出数据列表。

        Returns:
            docx 文件字节数据。
        """
        try:
            from docx import Document
            from docx.shared import Inches, Pt, RGBColor
            from docx.enum.text import WD_PARAGRAPH_ALIGNMENT
            from docx.oxml.ns import qn
        except ImportError:
            raise ImportError("请安装 python-docx: pip install python-docx")

        doc = Document()
        renderer = MathRenderer()

        # 设置默认字体
        style = doc.styles["Normal"]
        font = style.font
        font.name = "微软雅黑"
        font.size = Pt(11)
        style.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

        # 标题
        title = doc.add_heading("题库导出", level=0)
        title.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER

        for idx, item in enumerate(data, start=1):
            # 题型 + 难度标签
            type_name = self.TYPE_NAMES.get(item.get("type", 1), "单选")
            diff_name = self.DIFFICULTY_NAMES.get(item.get("difficulty", 3), "中等")
            subject = item.get("subject_name", "")

            # 题目标题
            heading_text = f"第{idx}题 [{type_name}] [{diff_name}]"
            if subject:
                heading_text += f" [{subject}]"
            doc.add_heading(heading_text, level=2)

            images = item.get('images') or []
            word_field(doc,item.get('content',''),images,self.upload_dir,strict=self.strict,renderer=renderer)
            if not has_markers(item):
                for index in range(len(images)):
                    word_field(doc,'{{img:'+str(index)+'}}',images,self.upload_dir,strict=self.strict,renderer=renderer)
            for index,option in enumerate(item.get('options') or []):
                word_field(doc,labelled_option(option,index),images,self.upload_dir,strict=self.strict,renderer=renderer)

            # 答案
            answer_str = self._fmt_answer(item.get("answer"))
            p_ans = word_field(doc,f"答案：{answer_str}",images,self.upload_dir,strict=self.strict,renderer=renderer)
            for run_ans in p_ans.runs:
                run_ans.bold = True
                run_ans.font.color.rgb = RGBColor(0x00, 0x80, 0x00)

            # 解析
            explanation = item.get("explanation")
            if explanation:
                doc.add_paragraph("")
                word_field(doc,'解析：'+explanation,images,self.upload_dir,strict=self.strict,renderer=renderer)

            # 分隔线
            doc.add_paragraph("─" * 50)

        doc.save(target)

    @staticmethod
    def _replace_placeholders_with_text(content: str) -> str:
        """将 {{img:N}} 替换为 [图片 N+1] 文本标记。

        图片实际嵌入在文本之后，此处仅做文本清理。
        """
        import re
        return re.sub(r"\{\{img:\d+\}\}", "[图片]", content)

    @staticmethod
    def _fmt_answer(answer: Any) -> str:
        if answer is None:
            return ""
        if isinstance(answer, bool):
            return "正确" if answer else "错误"
        if isinstance(answer, list):
            return "、".join(str(a) for a in answer)
        return str(answer)
