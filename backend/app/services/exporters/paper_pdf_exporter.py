"""试卷 PDF 导出器 — 试卷排版（标题页、试题、答题纸）。"""
from __future__ import annotations

import io
import re
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.platypus import (
    BaseDocTemplate, Frame, PageTemplate, Paragraph, Spacer,
    PageBreak, HRFlowable, KeepTogether,
)
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from app.config import settings
from app.services.watermark_service import WatermarkService
from app.services.exporters.math_layout import MathRenderer
from app.services.exporters.field_images import pdf_field, has_markers, option_rows
from app.services.exporters.paper_geometry import PDF_PAPER, image_box
from app.services.exporters.paper_sections import group_questions, section_heading
from app.services.exporters.symbol_normalize import clean_answer_text

TYPE_NAMES = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}
DIFF_NAMES = {1: "易", 2: "较易", 3: "中", 4: "较难", 5: "难"}

_IMG_PLACEHOLDER_RE = re.compile(r"\{\{img:\d+\}\}")


def _plain(text: str) -> str:
    """清理图片占位符并转义 XML 特殊字符，保证可安全传入 Paragraph。"""
    cleaned = _IMG_PLACEHOLDER_RE.sub("[图片]", text or "")
    return _xml_escape(cleaned)


def _attach_caption(block, text: str, style) -> bool:
    """把「第 N 题图」挂到最后一张图（或并排的一组图）下面，按图宽居中。"""
    from reportlab.platypus import Image as ReportLabImage, Table, TableStyle

    def apply(items):
        # 从尾部收集连续的图片（允许中间夹 Spacer），支持 图(1) 图(2) 并排
        collected = []
        for index in range(len(items) - 1, -1, -1):
            item = items[index]
            name = type(item).__name__
            if name == "Image":
                collected.append((index, item))
                continue
            if name == "Spacer":
                continue
            break
        if not collected:
            return False
        collected.reverse()
        images = [item for _, item in collected]
        first = collected[0][0]
        for index, _ in reversed(collected[1:]):
            del items[index]
        width = sum(image.drawWidth for image in images)
        caption = Paragraph(text, style)
        first_row = images + [""] * (len(images) - 1)
        table = Table([first_row, [caption] + [""] * (len(images) - 1)],
                      colWidths=[image.drawWidth for image in images])
        table.setStyle(TableStyle([
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("SPAN", (0, 1), (-1, 1)),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]))
        table.hAlign = "LEFT"
        items[first] = table
        return True

    if apply(block):
        return True
    for item in reversed(block):
        if type(item).__name__ == "KeepTogether":
            if apply(getattr(item, "_content", [])):
                return True
    return False


def _indent_items(items, indent: float, content_width: float):
    """把首行之外的图片/表格整体右移 indent（题号行保持顶格）。"""
    from reportlab.platypus import Image as ReportLabImage, Table, TableStyle

    # KeepTogether 里的图不能直接塞进表格单元格（会报 too large on page），先摊平
    flattened = []
    for item in items:
        if type(item).__name__ == "KeepTogether":
            flattened.extend(getattr(item, "_content", []))
        else:
            flattened.append(item)

    result = []
    for index, item in enumerate(flattened):
        # 只有开头的题干段落保持顶格；其余段落/图片/表格（含带图选项的段落）都要缩进
        if index == 0 and isinstance(item, Paragraph):
            result.append(item)
            continue
        if isinstance(item, Spacer):
            result.append(item)
            continue
        # 其余一律缩进：图片、选项表格、以及「选项标签 + 图片」的 KeepTogether

        wrapper = Table([["", item]], colWidths=[indent, content_width - indent])
        wrapper.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        wrapper.hAlign = "LEFT"
        result.append(wrapper)
    return result


def _count_pictures(flowables) -> int:
    """统计这组 flowable 里真正的图片个数（含 KeepTogether 内部）。"""
    total = 0
    for item in flowables:
        name = type(item).__name__
        if name == "Image":
            total += 1
        elif name == "KeepTogether":
            total += _count_pictures(getattr(item, "_content", []))
    return total


def _ends_with_picture(flowables) -> bool:
    """判断这组 flowable 是否以图片结尾（跳过图后的 Spacer，也看 KeepTogether 内部）。"""
    for item in reversed(list(flowables)):
        name = type(item).__name__
        if name == "Spacer":
            continue
        if name == "Image":
            return True
        if name == "KeepTogether":
            return _ends_with_picture(getattr(item, "_content", []))
        return False
    return False


class _PageNumberedCanvas(canvas.Canvas):
    """两遍输出，最后统一写「第 X 页 共 Y 页」（与参考卷页脚一致）。"""

    font_name = "Helvetica"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self._draw_footer(total)
            super().showPage()
        super().save()

    def _draw_footer(self, total):
        self.setFont(self.font_name, 9)
        self.setFillGray(0.35)
        self.drawCentredString(A4[0] / 2, 10 * mm, f"第 {self._pageNumber} 页 共 {total} 页")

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
        figure_captions: bool = True,
        strict: bool = True,
    ) -> io.BytesIO:
        """导出试卷为 PDF。

        Args:
            paper: Paper ORM 对象
            questions: load_questions_for_paper 的输出
            include_answers: 是否包含参考答案
            watermark: 是否添加水印
            username: 当前用户名
            strict: 公式渲染失败时是否抛出 ExportRenderError。
                默认 True：正式导出（API）必须把坏公式报成 422/413，
                不能悄悄退回原文当成功；传 False 时退回可读纯文本（降级）。

        Returns:
            io.BytesIO 包含 PDF 字节
        """
        self._register_fonts()
        renderer = MathRenderer()
        buf = io.BytesIO()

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

        # Frame 默认四周还有 6pt 内边距（SimpleDocTemplate 在 build 里才建 frame，
        # 构造后改不到），所以自己建一个零内边距的 Frame，让题号严格顶格。
        frame = Frame(
            PDF_PAPER.margin_left, PDF_PAPER.margin_bottom,
            PDF_PAPER.content_width, PDF_PAPER.content_height,
            leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id="normal",
        )
        doc = BaseDocTemplate(
            buf, pagesize=A4,
            leftMargin=PDF_PAPER.margin_left, rightMargin=PDF_PAPER.margin_right,
            topMargin=PDF_PAPER.margin_top, bottomMargin=PDF_PAPER.margin_bottom,
            pageTemplates=[PageTemplate(id="First", frames=[frame], onPage=on_page),
                           PageTemplate(id="Later", frames=[frame], onPage=on_page)],
        )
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
        # 版式对齐参考卷：大题标题加粗、题目不再单独占一行「(题型，X分)」，
        # 选择题/判断题不留答题空间也不画每题分隔线，填空题用行内下划线，解答题留大块空白。
        flow = []
        for group in group_questions(questions):
            for position, item in enumerate(group["questions"]):
                flow.append((group if position == 0 else None, group, item))
        questions = [item for _, _, item in flow]
        for i, (group, current_group, q) in enumerate(flow):
            if group:
                heading = Paragraph(f"<b>{_plain(section_heading(group))}</b>", cn["qheader"])
                heading.keepWithNext = True
                story.append(heading)
                story.append(Spacer(1, 2*mm))
            score = q.get("score", 5)
            question_type = int(q.get("type", 1) or 1)
            images = q.get('images') or []
            options = q.get('options') or []

            # 题号与题干同一行（与参考卷一致：1. 题干……）
            stem = f"{i + 1}. {q.get('content', '')}"
            if question_type == 3 and not options:
                stem = stem.rstrip() + "（　　）"
            if current_group is not None and current_group.get("per_score") is None:
                score_text = str(int(score)) if float(score).is_integer() else f"{float(score):g}"
                stem = stem.rstrip() + f"（{score_text}分）"

            # 悬挂缩进：题号那行顶格，其余续行缩进 2 个字（≈2×字号）
            indent = (cn['content'].fontSize or 10.5) * 2
            stem_style = cn['content'].clone('stem_indent', leftIndent=indent, firstLineIndent=-indent)
            inline_cap = (cn['content'].leading or 18.5) - 3
            block = list(pdf_field(stem, images, settings.UPLOAD_DIR, stem_style,
                                   max_width=question_box[0], max_height=question_box[1],
                                   max_inline_height=inline_cap, strict=strict, renderer=renderer))
            if not has_markers(q):
                # 图直接跟在题干后面：按参考卷做法在图下加「第 N 题图」图注
                for index in range(len(images)):
                    block.extend(pdf_field('{{img:'+str(index)+'}}', images, settings.UPLOAD_DIR, stem_style,
                                           max_width=question_box[0], max_height=question_box[1],
                                           max_inline_height=inline_cap, strict=strict, renderer=renderer))

            # 图注：题干以图结尾时，紧接在图下补「第 N 题图」（居中五号），
            # 位置必须在选项之前——参考卷就是"图 → 图注 → A/B/C/D"。
            # 只有单图的题目加「第 N 题图」：多图（图(1)/图(2) 并排）自带标注，
            # 图注挂在其中一张下面反而错位。
            if figure_captions and images and _ends_with_picture(block):
                # 图注要落在图片正下方（居中于图片宽度），而不是整行居中
                _attach_caption(block, _plain(f"第 {i + 1} 题图"), cn["caption"])

            if options:
                block.extend(option_rows(options, images, settings.UPLOAD_DIR, cn['options'],
                                         max_width=PDF_PAPER.content_width - indent,
                                         max_height=option_box[1], renderer=renderer))

            # 答题空间：选择题/判断题只写字母，不占位；填空题 8mm；解答题 20mm
            if question_type == 4:
                block.append(Spacer(1, 4*mm))
            elif question_type not in (1, 2, 3):
                block.append(Spacer(1, 20*mm))
            else:
                block.append(Spacer(1, 0.5*mm))

            # 除题号行外，图与选项统一缩进两字，与续行对齐
            block = _indent_items(block, indent, PDF_PAPER.content_width)

            # 只有真正短小的题才整块不拆页（阈值 30% 版心高）；
            # 阈值太高会把带图的长题整块推到下一页，反而留下大片空白。
            if self._block_height(block) <= PDF_PAPER.content_height * 0.30:
                story.append(KeepTogether(block))
            else:
                story.extend(block)

        # === 答题纸 ===
        if include_answers:
            story.append(PageBreak())
            story.append(Paragraph("<b>参考答案</b>", cn["title"]))
            story.append(Spacer(1, 5*mm))
            for i, q in enumerate(questions):
                answer = clean_answer_text(q.get("answer", ""))
                score = q.get("score", 5)
                story.extend(pdf_field(f"{i+1}. {answer}　　({score}分)",q.get('images') or [],settings.UPLOAD_DIR,cn['content'],
                                       max_width=question_box[0],max_height=question_box[1],
                                       max_inline_height=(cn['content'].leading or 18.5) - 3, strict=strict, renderer=renderer))
                if q.get("explanation"):
                    # 解析与正文同字号同倍行距：答案区上下间距才能一致
                    story.extend(pdf_field('解析：'+q['explanation'],q.get('images') or [],settings.UPLOAD_DIR,cn['content'],
                                           max_width=question_box[0],max_height=question_box[1],
                                           max_inline_height=(cn['content'].leading or 18.5) - 3, strict=strict, renderer=renderer))
                    story.append(Spacer(1, 2*mm))

        _PageNumberedCanvas.font_name = self._font_name or "Helvetica"
        doc.build(story, canvasmaker=_PageNumberedCanvas)
        buf.seek(0)
        return buf

    def _block_height(self, flowables) -> float:
        """估算一组 flowable 的总高，用于决定能否整块 keep-together。"""
        total = 0.0
        for item in flowables:
            try:
                total += item.wrap(PDF_PAPER.content_width, PDF_PAPER.content_height)[1]
            except Exception:
                return float("inf")
        return total

    def _cn_style(self, styles):
        """创建中文样式。"""
        # 字号/行距对齐参考卷：正文 10.5pt、行距 18.5pt
        cn_base = {
            "fontName": self._font_name or "Helvetica",
            "fontSize": 10.5,
            "leading": 18.5,
            "alignment": TA_LEFT,
        }
        return {
            "title": ParagraphStyle("cn_title", **{**cn_base, "fontSize": 18, "leading": 24, "alignment": TA_CENTER}),
            "info": ParagraphStyle("cn_info", **{**cn_base, "fontSize": 12, "alignment": TA_CENTER}),
            "qheader": ParagraphStyle("cn_qh", **{**cn_base, "fontSize": 10.5, "leading": 18.5, "keepWithNext": True}),
            "content": ParagraphStyle("cn_ct", **{**cn_base, "fontSize": 10.5, "leading": 18.5}),
            "options": ParagraphStyle("cn_opt", **{**cn_base, "fontSize": 10.5, "leading": 18.5}),
            "small": ParagraphStyle("cn_sm", **{**cn_base, "fontSize": 9, "leading": 14}),
            "caption": ParagraphStyle("cn_cap", **{**cn_base, "fontSize": 9, "leading": 11.5,
                                                     "spaceBefore": 0, "spaceAfter": 0,
                                                     "alignment": TA_CENTER}),
        }