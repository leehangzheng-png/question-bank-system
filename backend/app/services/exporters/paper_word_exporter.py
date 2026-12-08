"""试卷 Word 导出器 — A4 试卷排版（标题、试题、答题区域）。"""
from __future__ import annotations

import io

from docx import Document
from docx.shared import Pt, Cm, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn


from app.config import settings
from app.services.exporters.math_layout import MathRenderer
from app.services.exporters.field_images import word_field, has_markers, labelled_option
from app.services.exporters.paper_geometry import WORD_PAPER, image_box
from app.services.exporters.symbol_normalize import clean_answer_text
from app.services.exporters.paper_sections import group_questions, section_heading

TYPE_NAMES = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}


class PaperWordExporter:
    """试卷 Word 导出器。

    布局：试卷标题 → 考生信息栏 → 试题 →（可选）参考答案。
    """

    def export(self, paper, questions: list[dict], include_answers: bool = False,
               image_scale: str = "medium", figure_captions: bool = True) -> io.BytesIO:
        """导出试卷为 Word 文档。

        Args:
            paper: Paper ORM 对象
            questions: load_questions_for_paper 的输出
            include_answers: 是否包含参考答案

        Returns:
            io.BytesIO 包含 .docx 字节
        """
        doc = Document()
        renderer = MathRenderer()

        # 页面设置
        section = doc.sections[0]
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(2.5)
        # 图片上限与 PDF 共用同一套“版心比例”，只是版心宽度按 Word 的 25mm 页边距算
        question_box = image_box(WORD_PAPER, 'question', image_scale)
        option_box = image_box(WORD_PAPER, 'option', image_scale)

        # 设置默认字体
        style = doc.styles["Normal"]
        font = style.font
        font.name = "微软雅黑"
        font.size = Pt(11)
        style.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")

        # === 标题 ===
        title_para = doc.add_paragraph()
        title_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = title_para.add_run(paper.title or "试卷")
        run.bold = True
        run.font.size = Pt(20)

        # === 考试信息 ===
        info_para = doc.add_paragraph()
        info_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        info_run = info_para.add_run(
            f"总分：{paper.total_score}分　　"
            f"时间：{paper.time_limit_minutes or '不限'}分钟"
        )
        info_run.font.size = Pt(11)

        # 考生信息栏
        exam_info = doc.add_paragraph()
        exam_info.alignment = WD_ALIGN_PARAGRAPH.CENTER
        exam_info.add_run("姓名：________　　准考证号：________　　得分：________").font.size = Pt(11)

        doc.add_paragraph("")  # 空行

        # === 试题（按题型分大题；题号仍连续，参考答案顺序与之对齐）===
        flow = []
        for group in group_questions(questions):
            for position, item in enumerate(group["questions"]):
                flow.append((group if position == 0 else None, group, item))
        questions = [item for _, _, item in flow]
        for i, (section, current_group, q) in enumerate(flow):
            if section:
                heading_para = doc.add_paragraph()
                heading_para.paragraph_format.keep_with_next = True
                heading_run = heading_para.add_run(section_heading(section))
                heading_run.bold = True
                heading_run.font.size = Pt(12)
            score = q.get("score", 5)
            question_type = int(q.get("type", 1) or 1)
            images = q.get('images') or []
            options = q.get('options') or []

            # 题号与题干同段（与 PDF、参考卷一致）
            stem = f"{i+1}. {q.get('content', '')}"
            if question_type == 3 and not options:
                stem = stem.rstrip() + "（　　）"
            if current_group is not None and current_group.get("per_score") is None:
                score_text = str(int(score)) if float(score).is_integer() else f"{float(score):g}"
                stem = stem.rstrip() + f"（{score_text}分）"
            word_field(doc, stem, images, settings.UPLOAD_DIR,
                       max_width=question_box[0], max_height=question_box[1], renderer=renderer)
            if not has_markers(q):
                for index in range(len(images)):
                    word_field(doc, '{{img:'+str(index)+'}}', images, settings.UPLOAD_DIR,
                               max_width=question_box[0], max_height=question_box[1], renderer=renderer)
                    if figure_captions and images[index]:
                        # Word 里图是逐张追加的，最后一张后面补图注
                        if index == len(images) - 1:
                            caption = doc.add_paragraph()
                            caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
                            caption.paragraph_format.space_after = Pt(6)
                            caption.add_run(f"第 {i + 1} 题图").font.size = Pt(10.5)

            # 选项：短选项一行多个（最多 4 个），长选项一行 2 个
            if options:
                # 带图的选项必须独占一段，否则图片会挂到错误的选项上
                if any("{{img:" in option for option in options):
                    per_row = 1
                else:
                    per_row = 4 if all(len(option) <= 12 for option in options) else 2
                for start in range(0, len(options), per_row):
                    row = options[start:start + per_row]
                    text = "　　".join(
                        labelled_option(option, start + offset) for offset, option in enumerate(row)
                    )
                    word_field(doc, text, images, settings.UPLOAD_DIR,
                               max_width=option_box[0], max_height=option_box[1], renderer=renderer)

            # 答题空间：选择题/判断题不占位；填空题 8mm；解答题 20mm
            if question_type == 4:
                gap = doc.add_paragraph("")
                gap.paragraph_format.space_before = Pt(6)
            elif question_type not in (1, 2, 3):
                gap = doc.add_paragraph("")
                gap.paragraph_format.space_before = Pt(24)
            else:
                gap = None

        # === 参考答案 ===
        if include_answers:
            doc.add_page_break()
            ans_title = doc.add_paragraph()
            ans_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
            ans_run = ans_title.add_run("参考答案")
            ans_run.bold = True
            ans_run.font.size = Pt(16)

            doc.add_paragraph("")
            for i, q in enumerate(questions):
                ans_para = word_field(doc,f"{i+1}. {clean_answer_text(q.get('answer', ''))}",q.get('images') or [],settings.UPLOAD_DIR,
                                      max_width=question_box[0],max_height=question_box[1],renderer=renderer)
                for ans_run in ans_para.runs:
                    ans_run.font.size = Pt(11)

                if q.get("explanation"):
                    word_field(doc,'解析：'+q['explanation'],q.get('images') or [],settings.UPLOAD_DIR,
                               max_width=question_box[0],max_height=question_box[1],renderer=renderer)

        buf = io.BytesIO()
        doc.save(buf)
        buf.seek(0)
        return buf