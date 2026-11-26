"""PPT lessons: ordered fields and pictures continue onto bounded slides."""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any, BinaryIO, Iterable
from loguru import logger
from app.services.watermark_service import WatermarkService
from app.services.asset_paths import existing_image_path
from .render_error import ExportRenderError
from .field_images import has_markers, parts, image_points
from .ppt_text_layout import TextLayout

ExportRow = dict[str, Any]
TYPE_NAMES = {1: '单选题', 2: '多选题', 3: '判断题', 4: '填空题', 5: '简答题'}
DIFF_NAMES = {1: '容易', 2: '较易', 3: '中等', 4: '较难', 5: '困难'}


def option_label(index):
    label = ''
    while index >= 0:
        index, digit = divmod(index, 26)
        label = chr(65 + digit) + label
        index -= 1
    return label


def text_chunks(value, layout):
    """Measured display lines, at most five per text box."""
    lines = []
    for line in layout.lines(value):
        lines.append(line)
        if len(lines) == 5:
            yield '\n'.join(lines)
            lines.clear()
    if lines:
        yield '\n'.join(lines)


class PptExporter:
    """Each question starts on its own slide; overflow gets labelled continuations."""
    MAX_SLIDES = 2000
    _BODY_TOP = 1.35
    _BODY_BOTTOM = 6.85

    def __init__(self, upload_dir: str | Path = 'uploads', *, strict: bool = False):
        self.upload_dir = Path(upload_dir)
        self.strict = strict

    def export(self, data: list[ExportRow], include_answers=False, watermark=True, username='') -> bytes:
        output = io.BytesIO()
        self.export_to_file(data, output, watermark=watermark, username=username, include_answers=include_answers)
        return output.getvalue()

    def export_to_file(self, data: Iterable[ExportRow], target: BinaryIO, watermark=True,
                       username='', include_answers=False):
        from pptx import Presentation
        from pptx.util import Inches
        data = list(data)
        prs = Presentation()
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
        wm = WatermarkService(username=username, enabled=watermark)
        layout = TextLayout()
        from .math_layout import MathRenderer
        renderer = MathRenderer()
        for number, item in enumerate(data, 1):
            self._field_slides(prs, item, number, len(data), include_answers, watermark, wm, layout, renderer)
        # Do not publish any bytes until all fields/images and budgets pass.
        prs.save(target)

    def _segments(self, item, include_answers):
        images = item.get('images') or []
        yield from parts(item.get('content') or '', images, strict=self.strict)
        # Without field references historical images belong after the stem.
        # Markers in hidden answer fields exclude those pictures from the body.
        if not has_markers(item):
            yield from (('image', path) for path in images)
        for index, option in enumerate(item.get('options') or []):
            label = option_label(index)
            text = re.sub(r'^\s*' + re.escape(label) + r'\s*[.．、:：)）]\s*', '', option or '')
            yield from parts(label + '. ' + text, images, strict=self.strict)
        if include_answers:
            answer = self._format_answer(item.get('answer'))
            if answer:
                yield from parts('答案：' + answer, images, strict=self.strict)
            if item.get('explanation'):
                yield from parts('解析：' + item['explanation'], images, strict=self.strict)

    def _picture_size(self, value):
        path = existing_image_path(self.upload_dir, value)
        if path is None:
            raise ValueError('image unavailable')
        width, height = image_points(path)
        scale = min(756 / width, 252 / height, 1)
        return path, width * scale / 72, height * scale / 72

    def _field_slides(self, prs, item, number, total, include_answers, watermark, wm, layout, renderer):
        from pptx.util import Inches, Pt
        from pptx.dml.color import RGBColor
        from pptx.enum.text import MSO_AUTO_SIZE
        slide, cursor, part_number = None, 0., 0

        def new_slide():
            nonlocal slide, cursor, part_number
            if len(prs.slides) >= self.MAX_SLIDES:
                raise ExportRenderError('layout_limit')
            part_number += 1
            slide = self._new_slide(prs, item, number, total, part_number, watermark, wm, layout)
            cursor = self._BODY_TOP

        new_slide()
        segments = iter(self._segments(item, include_answers))
        current = next(segments, None)
        while current is not None:
            following = next(segments, None)
            kind, value = current
            from .math_segments import math_segments
            if kind == 'text' and any(k != 'text' for k,_ in math_segments(value)):
                from .ppt_math_layout import math_rows
                for row in math_rows(value,layout,renderer):
                    height=max((part[3] for part in row),default=26)/72
                    if height>self._BODY_BOTTOM-self._BODY_TOP:
                        raise ExportRenderError('formula_budget')
                    if cursor+height>self._BODY_BOTTOM:
                        new_slide()
                    x=.8
                    for part_kind,part,width,part_height in row:
                        if part_kind=='formula':
                            top=cursor+(height-part.height/72)/2
                            picture=slide.shapes.add_picture(io.BytesIO(part.png), Inches(x), Inches(top),
                                width=Pt(part.width), height=Pt(part.height))
                            picture._element.nvPicPr.cNvPr.set('descr',part.source)
                        else:
                            box=slide.shapes.add_textbox(Inches(x), Inches(cursor+(height-26/72)/2),
                                                        Pt(width+1),Pt(26))
                            frame=box.text_frame
                            frame.auto_size=MSO_AUTO_SIZE.NONE
                            frame.word_wrap=False
                            frame.margin_left=frame.margin_right=frame.margin_top=frame.margin_bottom=0
                            p=frame.paragraphs[0];p.text=part
                            self._display_font(p,layout.font_name)
                            p.font.size=Pt(18)
                            p.font.color.rgb=RGBColor(0x1E,0x29,0x3B)
                            p.line_spacing=Pt(24)
                        x+=width/72
                    cursor+=height+.08
            elif kind == 'text':
                chunks = iter(text_chunks(value, layout))
                chunk = next(chunks, None)
                while chunk is not None:
                    next_chunk = next(chunks, None)
                    height = max(.45, len(chunk.split('\n')) / 3 + .15)
                    keep_image = next_chunk is None and following is not None and following[0] == 'image'
                    picture_height = 0.
                    if keep_image:
                        try:
                            picture_height = self._picture_size(following[1])[2] + .08
                        except (OSError, ValueError, TypeError):
                            # Rendering below supplies the existing strict
                            # error or visible placeholder for a broken asset.
                            picture_height = .4
                    if cursor + height + picture_height > self._BODY_BOTTOM:
                        new_slide()
                    box = slide.shapes.add_textbox(Inches(.8), Inches(cursor), Inches(11.5), Inches(height))
                    frame = box.text_frame
                    frame.word_wrap = True
                    frame.margin_top = frame.margin_bottom = 0
                    p = frame.paragraphs[0]
                    p.text = chunk
                    self._display_font(p, layout.font_name)
                    p.font.size = Pt(18)
                    p.font.color.rgb = RGBColor(0x1E, 0x29, 0x3B)
                    p.line_spacing = Pt(24)
                    cursor += height + .08
                    chunk = next_chunk
            else:
                try:
                    path, iw, ih = self._picture_size(value)
                    if cursor + ih > self._BODY_BOTTOM:
                        new_slide()
                    slide.shapes.add_picture(str(path), Inches(.9), Inches(cursor),
                                             width=Inches(iw), height=Inches(ih))
                    cursor += ih + .12
                except ExportRenderError:
                    raise
                except Exception as exc:
                    if self.strict:
                        raise ExportRenderError('image_rendering') from exc
                    logger.warning('PPT图片无法嵌入：{}', type(exc).__name__)
                    if cursor + .4 > self._BODY_BOTTOM:
                        new_slide()
                    box = slide.shapes.add_textbox(Inches(.9), Inches(cursor), Inches(8), Inches(.3))
                    box.text = '[图片不可用]'
                    cursor += .4
            current = following

    def _new_slide(self, prs, item, number, total, part, watermark, wm, layout):
        from pptx.util import Inches, Pt
        from pptx.dml.color import RGBColor
        from pptx.enum.text import PP_ALIGN
        from pptx.enum.shapes import MSO_SHAPE
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor(255, 255, 255)
        if watermark:
            self._add_watermark(slide, wm.text, RGBColor(0xE2, 0xE8, 0xF0))
        for top, height, color in ((0, .08, (0x4F, 0x46, 0xE5)), (6.95, .55, (0xF8, 0xFA, 0xFC))):
            bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, Inches(top), prs.slide_width, Inches(height))
            bar.fill.solid()
            bar.fill.fore_color.rgb = RGBColor(*color)
            bar.line.fill.background()
        box = slide.shapes.add_textbox(Inches(.8), Inches(.25), Inches(11.5), Inches(.4))
        p = box.text_frame.paragraphs[0]
        p.text = f'第 {number} 题 · {TYPE_NAMES.get(item.get("type"), "题目")} · {DIFF_NAMES.get(item.get("difficulty"), "中等")}'
        if part > 1:
            p.text += f'（续 {part}）'
        self._display_font(p, layout.font_name)
        p.font.size = Pt(14)
        p.font.color.rgb = RGBColor(0x4F, 0x46, 0xE5)
        box.text_frame.word_wrap = False
        subject = item.get('subject_name') or ''
        if subject:
            metadata = slide.shapes.add_textbox(Inches(.8), Inches(.72), Inches(11.5), Inches(.35))
            metadata.text_frame.word_wrap = False
            p = metadata.text_frame.paragraphs[0]
            p.text = layout.fit_metadata('科目：' + subject)
            p.font.size = Pt(12)
            self._display_font(p, layout.font_name)
            slide.notes_slide.notes_text_frame.text = '科目（原文）：' + subject
        footer = slide.shapes.add_textbox(Inches(.8), Inches(7.02), Inches(11.5), Inches(.35))
        p = footer.text_frame.paragraphs[0]
        p.text = f'题库管理系统 · {number}/{total} · 第 {part} 页'
        p.font.size = Pt(9)
        p.alignment = PP_ALIGN.RIGHT
        return slide

    @staticmethod
    def _display_font(paragraph, name):
        from pptx.oxml.xmlchemy import OxmlElement
        paragraph.font.name = name
        properties = paragraph._p.get_or_add_pPr().get_or_add_defRPr()
        for tag in ('a:ea', 'a:cs'):
            node = OxmlElement(tag)
            node.set('typeface', name)
            properties.append(node)

    @staticmethod
    def _add_watermark(slide, text, color):
        from pptx.util import Inches, Pt
        from pptx.enum.text import PP_ALIGN
        box = slide.shapes.add_textbox(Inches(1.5), Inches(2.6), Inches(10.3), Inches(2.2))
        box.rotation = 330
        p = box.text_frame.paragraphs[0]
        p.text, p.font.size, p.font.bold, p.font.color.rgb = text, Pt(54), True, color
        p.alignment = PP_ALIGN.CENTER

    @staticmethod
    def _format_answer(answer):
        if answer is None:
            return ''
        if isinstance(answer, list):
            return ', '.join(str(a) for a in answer)
        return str(answer)

    @staticmethod
    def _clean_placeholders(content):
        return re.sub(r'\{\{img:\d+\}\}', '[图片]', content)
