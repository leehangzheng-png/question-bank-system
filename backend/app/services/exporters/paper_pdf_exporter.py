"""试卷 PDF 导出器 — 试卷排版（标题页、试题、答题纸）。"""
from __future__ import annotations

import io
import re
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer,
    PageBreak, HRFlowable,
)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from app.config import settings
from app.services.watermark_service import WatermarkService
from app.services.exporters.math_layout import MathRenderer
from app.services.exporters.field_images import pdf_field, has_markers, labelled_option
from app.services.exporters.paper_geometry import PDF_PAPER, image_box
from app.services.exporters.paper_sections import group_questions, section_heading

TYPE_NAMES = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}
DIFF_NAMES = {1: "易", 2: "较易", 3: "中", 4: "较难", 5: "难"}

_IMG_PLACEHOLDER_RE = re.compile(r"\{\{img:\d+\}\}")


def _plain(text: str) -> str:
    """清理图片占位符并转义 XML 特殊字符，保证可安全传入 Paragraph。"""
    cleaned = _IMG_PLACEHOLDER_RE.sub("[图片]", text or "")
    return _xml_escape(cleaned)


class PaperPdfExporter:
    """试卷 PDF 导出器。

    布局：标题页（试卷名 + 考生信息）→ 试题（无答案）→ 答题纸。
    """

    def __init__(self):
        # Shared registration supplies CJK or fails explicitly before rendering.
        self._font_name: str | None = None

    def _register_fonts(self):
        from .chinese_font import register_chinese_font
        self._font_name = register_chinese_font()

    def export(
        self, paper, questions: list[dict],
        include_answers: bool = False,
        watermark: bool = True,
        username: str = "",
        image_scale: str = "medium",
        cover_page: bool = False,
    ) -> io.BytesIO:
        """导出试卷为 PDF。

        Args:
            paper: Paper ORM 对象
            questions: load_questions_for_paper 的输出
            include_answers: 是否包含参考答案
            watermark: 是否添加水印
            username: 当前用户名

        Returns:
            io.BytesIO 包含 PDF 字节
        """
        self._register_fonts()
        renderer = MathRenderer()
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A4,
                                topMargin=PDF_PAPER.margin_top, bottomMargin=PDF_PAPER.margin_bottom,
                                leftMargin=PDF_PAPER.margin_left, rightMargin=PDF_PAPER.margin_right)
        # 图片上限由版心比例决定（question/option 各一档），与 Word 导出共用同一套
        question_box = image_box(PDF_PAPER, 'question', image_scale)
        option_box = image_box(PDF_PAPER, 'option', image_scale)

        # 水印（传入已注册的中文字体，避免中文水印乱码）
        wm = WatermarkService(
            username=username,
            opacity=settings.WATERMARK_OPACITY,
            enabled=watermark,
            pdf_font=self._font_name or "Helvetica",
        )
        # WatermarkService 自身在 disabled 时执行 no-op；ReportLab 仍需要可调用对象。
        on_page = wm.on_pdf_page
        styles = getSampleStyleSheet()
        cn = self._cn_style(styles)

        story = []

        # === 卷首（与试题同页，不再单独占一整页）===
        # 旧版把标题单独排成一页，页尾会留下半页空白；现在标题块压缩到约 60mm，
        # 下面直接接第一道题。需要正式封面时传 cover_page=True。
        if cover_page:
            story.append(Spacer(1, 40*mm))
        else:
            story.append(Spacer(1, 6*mm))
        story.append(Paragraph(f"<b>{_plain(paper.title or '试卷')}</b>", cn["title"]))
        story.append(Spacer(1, 4*mm))
        story.append(Paragraph(f"总分：{paper.total_score}分　时间：{paper.time_limit_minutes or '不限'}分钟", cn["info"]))
        story.append(Spacer(1, 4*mm))
        story.append(HRFlowable(width="90%", thickness=1, color="#333"))
        story.append(Spacer(1, 4*mm))
        story.append(Paragraph("准考证号：________________　　姓名：________________　　得分：________", cn["info"]))
        if cover_page:
            story.append(PageBreak())
        else:
            story.append(Spacer(1, 6*mm))

        # === 试题（按题型分大题；题号仍连续，参考答案顺序与之对齐）===
        flow = []
        for group in group_questions(questions):
            for position, item in enumerate(group["questions"]):
                flow.append((section_heading(group) if position == 0 else None, item))
        questions = [item for _, item in flow]
        for i, (section, q) in enumerate(flow):
            if section:
                heading = Paragraph(f"<b>{_plain(section)}</b>", cn["qheader"])
                heading.keepWithNext = True
                story.append(heading)
                story.append(Spacer(1, 3*mm))
            type_name = TYPE_NAMES.get(q.get("type", 1), "未知")
            score = q.get("score", 5)

            # 题号 + 题型 + 配分
            header = f"<b>{i+1}.</b> ({type_name}，{score}分)"
            story.append(Paragraph(header, cn["qheader"]))
            header_gap = Spacer(1, 2*mm)
            header_gap.keepWithNext = True
            story.append(header_gap)

            images=q.get('images') or []
            story.extend(pdf_field(q.get('content',''),images,settings.UPLOAD_DIR,cn['content'],
                                   max_width=question_box[0],max_height=question_box[1],renderer=renderer))
            if not has_markers(q):
                for index in range(len(images)):
                    story.extend(pdf_field('{{img:'+str(index)+'}}',images,settings.UPLOAD_DIR,cn['content'],
                                           max_width=question_box[0],max_height=question_box[1],renderer=renderer))
            for index,option in enumerate(q.get('options') or []):
                story.extend(pdf_field(labelled_option(option,index),images,settings.UPLOAD_DIR,cn['options'],
                                       max_width=option_box[0],max_height=option_box[1],renderer=renderer))

            # 答题空间：选择题/判断题只需写字母，留 8mm；填空与解答题留 15mm
            answer_gap = 8*mm if q.get("type") in (1, 2, 3) else 15*mm
            story.append(Spacer(1, answer_gap))
            story.append(HRFlowable(width="60%", thickness=0.5, color="#ddd", spaceAfter=5*mm))

        # === 答题纸 ===
        if include_answers:
            story.append(PageBreak())
            story.append(Paragraph("<b>参考答案</b>", cn["title"]))
            story.append(Spacer(1, 5*mm))
            for i, q in enumerate(questions):
                answer = str(q.get("answer", ""))
                score = q.get("score", 5)
                story.extend(pdf_field(f"{i+1}. {answer}　　({score}分)",q.get('images') or [],settings.UPLOAD_DIR,cn['content'],
                                       max_width=question_box[0],max_height=question_box[1],renderer=renderer))
                if q.get("explanation"):
                    story.extend(pdf_field('解析：'+q['explanation'],q.get('images') or [],settings.UPLOAD_DIR,cn['small'],
                                           max_width=question_box[0],max_height=question_box[1],renderer=renderer))
                    story.append(Spacer(1, 2*mm))

        doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
        buf.seek(0)
        return buf

    def _cn_style(self, styles):
        """创建中文样式。"""
        cn_base = {
            "fontName": self._font_name or "Helvetica",
            "fontSize": 10,
            "leading": 16,
            "alignment": TA_LEFT,
        }
        return {
            "title": ParagraphStyle("cn_title", **{**cn_base, "fontSize": 18, "leading": 24, "alignment": TA_CENTER}),
            "info": ParagraphStyle("cn_info", **{**cn_base, "fontSize": 12, "alignment": TA_CENTER}),
            "qheader": ParagraphStyle("cn_qh", **{**cn_base, "fontSize": 11, "leading": 18, "keepWithNext": True}),
            "content": ParagraphStyle("cn_ct", **{**cn_base, "fontSize": 11, "leading": 20}),
            "options": ParagraphStyle("cn_opt", **{**cn_base, "fontSize": 11, "leading": 20, "leftIndent": 15}),
            "small": ParagraphStyle("cn_sm", **{**cn_base, "fontSize": 9, "leading": 14}),
        }