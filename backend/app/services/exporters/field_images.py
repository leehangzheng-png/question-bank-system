"""Shared field-level image references for visual exporters."""
import re
import base64
import math
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from PIL import Image as PillowImage
from app.services.asset_paths import existing_image_path
from app.services.exporters.render_error import ExportRenderError
from app.services.question_image_fields import question_image_texts
from .math_segments import render_segments
from .paper_geometry import fit_image_size
from .math_layout import MathRenderer

MARKER=re.compile(r'\{\{img:(\d+)\}\}')


def has_markers(item):
    return any(MARKER.search(text or '') for text in question_image_texts(item))


def labelled_option(option,index):
    clean=re.sub(r'^\s*[A-H]\s*[.．、:：)）]\s*','',option or '').strip()
    return f'{chr(65+index)}. {clean}'


def parts(text,images,*,strict=False):
    last=0
    for match in MARKER.finditer(text or ''):
        if match.start()>last:yield 'text',text[last:match.start()]
        index=int(match[1])
        if index<len(images) and images[index]:yield 'image',images[index]
        elif strict:raise ExportRenderError('image_rendering')
        else:yield 'text','[图片不可用]'
        last=match.end()
    if last<len(text or ''):yield 'text',text[last:]


def image_dimensions(path):
    with PillowImage.open(path) as image:return image.size


def image_points(path):
    """Use bounded square-pixel resolution; legacy/invalid metadata uses 96dpi.

    Native Office/WMF renderers record their resolution in the PNG. Pixels
    alone would enlarge their diagrams on re-export. Metadata may reduce
    size, but must never enlarge a legacy image or distort its aspect ratio.
    """
    with PillowImage.open(path) as image:
        width, height = image.size
        dpi = image.info.get('dpi')
    resolution = 96.
    if isinstance(dpi, (tuple, list)) and len(dpi) == 2:
        try:
            x, y = map(float, dpi)
            if (all(math.isfinite(v) and 96 <= v <= 1200 for v in (x, y))
                    and abs(x-y) <= max(x, y) * .02):
                resolution = (x+y)/2
        except (TypeError, ValueError, OverflowError):
            resolution = 96.
    return width * 72 / resolution, height * 72 / resolution


def rich_parts(text, images, *, strict=False):
    for kind, value in render_segments(text):
        if kind == 'text':
            yield from parts(value, images, strict=strict)
        else:
            yield kind, value


def word_field(doc,text,images,root,*,max_width=360,max_height=252,strict=False,style=None,renderer=None):
    from docx.shared import Pt
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    paragraph=doc.add_paragraph(style=style)
    renderer = renderer or MathRenderer()
    size = paragraph.style.font.size or doc.styles['Normal'].font.size
    for kind,value in rich_parts(text,images,strict=strict):
        if kind=='text':paragraph.add_run(value);continue
        if kind in ('math', 'display'):
            formula = renderer.render(value, size=size.pt if size else 11, display=kind == 'display')
            run = paragraph.add_run()
            if kind == 'display':
                run.add_break()
            picture = run.add_picture(BytesIO(formula.png), width=Pt(formula.width), height=Pt(formula.height))
            picture._inline.docPr.set('descr', 'LaTeX: ' + value)
            picture._inline.docPr.set('title', '数学公式')
            position = OxmlElement('w:position')
            position.set(qn('w:val'), str(round(formula.baseline * 2)))
            run._r.get_or_add_rPr().append(position)
            if kind == 'display':
                run.add_break()
            continue
        path=existing_image_path(Path(root),value)
        try:
            if path is None:raise ValueError('image unavailable')
            width,height=image_points(path)
            draw_width,draw_height=fit_image_size(width,height,max_width,max_height)
            run=paragraph.add_run();run.add_break()
            run.add_picture(str(path),width=Pt(draw_width),height=Pt(draw_height))
            run.add_break()
        except Exception as exc:
            if strict:raise ExportRenderError('image_rendering') from exc
            paragraph.add_run('[图片不可用]')
    return paragraph


def pdf_field(text,images,root,style,*,max_width=430,max_height=220,strict=False,renderer=None):
    from reportlab.platypus import Image,Paragraph,Spacer,KeepTogether
    flow=[]
    current = []
    renderer = renderer or MathRenderer()
    def flush():
        value = ''.join(current)
        if value.strip():
            # Let tall inline fractions reserve real space between baselines.
            paragraph_style = style.clone('math_' + style.name, autoLeading='max')
            flow.append(Paragraph(value, paragraph_style))
        current.clear()
    for kind,value in rich_parts(text,images,strict=strict):
        if kind=='text':
            current.append(escape(value).replace('\n','<br/>'))
            continue
        if kind in ('math', 'display'):
            formula = renderer.render(value, size=style.fontSize, display=kind == 'display',
                                      max_width=max_width - style.leftIndent - style.rightIndent)
            if kind == 'display':
                flush()
                flow.append(Image(BytesIO(formula.png), width=formula.width, height=formula.height, hAlign='LEFT'))
            else:
                encoded = base64.b64encode(formula.png).decode('ascii')
                current.append(f'<img src="data:image/png;base64,{encoded}" '
                               f'width="{formula.width}" height="{formula.height}" valign="{formula.baseline}"/>')
            continue
        flush()
        path=existing_image_path(Path(root),value)
        try:
            if path is None:raise ValueError('image unavailable')
            width,height=image_points(path)
            draw_width,draw_height=fit_image_size(width,height,max_width,max_height)
            image=Image(str(path),width=draw_width,height=draw_height,hAlign='LEFT')
            # Keep a short option label on the same page as its picture.
            if flow and isinstance(flow[-1],Paragraph) and len(flow[-1].getPlainText())<100:
                flow[-1]=KeepTogether([flow[-1],image])
            else:flow.append(image)
            flow.append(Spacer(1,4))
        except Exception as exc:
            if strict:raise ExportRenderError('image_rendering') from exc
            flow.append(Paragraph('[图片不可用]',style))
    flush()
    return flow