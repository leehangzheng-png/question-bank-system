"""PDF 导出器 — reportlab 纯 Python 实现。

- 每题单独分页（PageBreak）
- 题目内容 + 选项 + 答案 + 解析
- 图片嵌入（reportlab.platypus.Image，自动等比缩放）
- 中文字体：共享系统 TrueType/CJK CID 策略，不回退为拉丁字体
- 水印：对角线 + 底部文字（可配置）
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any, BinaryIO, Iterable
from xml.sax.saxutils import escape as xml_escape

from app.services.watermark_service import WatermarkService
from app.services.asset_paths import existing_image_path
from app.services.exporters.math_layout import MathRenderer
from app.services.exporters.field_images import pdf_field, has_markers, labelled_option

ExportRow = dict[str, Any]


class PdfExporter:
    """PDF 导出器（reportlab）。"""

    TYPE_NAMES: dict[int, str] = {1: "单选", 2: "多选", 3: "判断", 4: "填空", 5: "简答"}
    DIFFICULTY_NAMES: dict[int, str] = {1: "容易", 2: "较易", 3: "中等", 4: "较难", 5: "困难"}

    def __init__(self, upload_dir: str | Path = "uploads", *, strict: bool = False) -> None:
        """初始化 PDF 导出器。

        Args:
            upload_dir: 上传文件根目录。
        """
        self.upload_dir = Path(upload_dir)
        self.strict = strict

    def export(
        self, data: list[ExportRow],
        watermark: bool = True,
        username: str = "",
    ) -> bytes:
        output = io.BytesIO()
        self.export_to_file(data, output, watermark=watermark, username=username)
        return output.getvalue()

    def export_to_file(self, data: Iterable[ExportRow], target: BinaryIO, watermark: bool = True, username: str = '') -> None:
        """将题目导出为 PDF 字节流。

        Args:
            data: 导出数据列表。
            watermark: 是否添加水印。
            username: 当前用户名（用于水印）。

        Returns:
            PDF 文件字节数据。
        """
        try:
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
            from reportlab.lib.units import cm, mm
            from reportlab.lib.enums import TA_LEFT, TA_CENTER
            from reportlab.lib.colors import HexColor
            from reportlab.platypus import (
                SimpleDocTemplate, Paragraph, Spacer,
                PageBreak, Image, Table, TableStyle,
            )
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
        except ImportError:
            raise ImportError("请安装 reportlab: pip install reportlab")

        # 注册中文字体
        cn_font = self._register_cn_font()
        renderer = MathRenderer()

        # Document layout grows with bounded worker input; it is not constant memory.
        data = list(data)
        doc = SimpleDocTemplate(
            target,
            pagesize=A4,
            topMargin=2 * cm,
            bottomMargin=2 * cm,
            leftMargin=2 * cm,
            rightMargin=2 * cm,
        )

        # 水印（传入已注册的中文字体，避免中文水印乱码）
        from app.config import settings
        wm = WatermarkService(
            username=username,
            opacity=settings.WATERMARK_OPACITY,
            enabled=watermark,
            pdf_font=cn_font,
        )
        # WatermarkService 在 disabled 时已是 no-op；两种 PDF 共用同一回调约定。
        on_page = wm.on_pdf_page

        # 样式
        title_style = ParagraphStyle(
            "CNTitle", fontName=cn_font, fontSize=18,
            leading=24, alignment=TA_CENTER, spaceAfter=10 * mm,
        )
        heading_style = ParagraphStyle(
            "CNHeading", fontName=cn_font, fontSize=13,
            leading=18, spaceBefore=6 * mm, spaceAfter=3 * mm,
            textColor=HexColor("#333333"),
        )
        body_style = ParagraphStyle(
            "CNBody", fontName=cn_font, fontSize=10,
            leading=16, spaceAfter=2 * mm,
        )
        answer_style = ParagraphStyle(
            "CNAnswer", fontName=cn_font, fontSize=11,
            leading=16, spaceBefore=4 * mm, spaceAfter=2 * mm,
            textColor=HexColor("#008000"),
        )
        explain_style = ParagraphStyle(
            "CNExplain", fontName=cn_font, fontSize=10,
            leading=14, spaceBefore=2 * mm,
            textColor=HexColor("#666666"),
        )

        story: list = []

        # 封面标题
        story.append(Paragraph("题库导出", title_style))
        story.append(Spacer(1, 5 * mm))
        story.append(Paragraph(f"共 {len(data)} 道题目", body_style))
        story.append(PageBreak())

        page_width = A4[0] - 4 * cm  # 可用宽度

        for idx, item in enumerate(data, start=1):
            type_name = self.TYPE_NAMES.get(item.get("type", 1), "单选")
            diff_name = self.DIFFICULTY_NAMES.get(item.get("difficulty", 3), "中等")
            subject = item.get("subject_name", "")

            header = f"第{idx}题  [{type_name}]  [{diff_name}]"
            if subject:
                header += f"  [{subject}]"
            story.append(Paragraph(xml_escape(header), heading_style))

            images = item.get('images') or []
            story.extend(pdf_field(item.get('content',''),images,self.upload_dir,body_style,max_width=page_width,strict=self.strict,renderer=renderer))
            if not has_markers(item):
                for index in range(len(images)):
                    story.extend(pdf_field('{{img:'+str(index)+'}}',images,self.upload_dir,body_style,max_width=page_width,strict=self.strict,renderer=renderer))
            for index,option in enumerate(item.get('options') or []):
                story.extend(pdf_field(labelled_option(option,index),images,self.upload_dir,body_style,max_width=page_width,strict=self.strict,renderer=renderer,allow_inline=False))

            # 答案
            answer_str = self._fmt_answer(item.get("answer"))
            story.extend(pdf_field('答案：'+answer_str,images,self.upload_dir,answer_style,max_width=page_width,strict=self.strict,renderer=renderer))

            # 解析
            explanation = item.get("explanation")
            if explanation:
                story.extend(pdf_field('解析：'+explanation,images,self.upload_dir,explain_style,max_width=page_width,strict=self.strict,renderer=renderer))

            story.append(PageBreak())

        doc.build(story, onFirstPage=on_page, onLaterPages=on_page)

    # ----------------------------------------------------------------
    # 中文字体注册
    # ----------------------------------------------------------------

    def _register_cn_font(self) -> str:
        from .chinese_font import register_chinese_font
        return register_chinese_font()

    # ----------------------------------------------------------------
    # 工具方法
    # ----------------------------------------------------------------

    @staticmethod
    def _clean_placeholders(content: str) -> str:
        """将 {{img:N}} 替换为 [图片] 标记。"""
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