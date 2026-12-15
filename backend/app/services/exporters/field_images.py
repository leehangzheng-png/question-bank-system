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
from .font_fallback import escape_with_fallback
from .formula_degrade import plain_text, split_top_level
from .symbol_normalize import normalize_export_text
from .math_segments import render_segments
from .paper_geometry import fit_image_size
from .math_layout import MathRenderer

MARKER=re.compile(r'\{\{img:(\d+)\}\}')
# 短小的「数值/变量 + 比较符 + 数值」片段（如 0≤t≤36、x=2）单独渲染成公式，
# 否则中文按字断行会从中间把它拆开（变成「（0≤t≤」/「36）」）。
_TOKEN = re.compile(r'(?<![0-9A-Za-z.$])([0-9A-Za-z.]+(?:[ \t]*[≤≥≈=±×÷][ \t]*[0-9A-Za-z.]+)+)(?![0-9A-Za-z.$])')
# 数学命令 → Unicode 字符：用 <nobr> 包成不可断行的文本，比公式图片更好排版
_SYMBOL_TEXT = {r'\leq': '≤', r'\le': '≤', r'\geq': '≥', r'\ge': '≥',
                r'\neq': '≠', r'\ne': '≠', r'\approx': '≈', r'\pm': '±',
                r'\times': '×', r'\div': '÷', r'\lt': '<', r'\gt': '>', r'\circ': '°'}


_REL_ONLY = re.compile(r'^\s*\\(?:leq|le|geq|ge|neq|ne|lt|gt|pm|times|div|cdot|approx)'
                       r'|^\s*[<>=]\s*$')
_SHORT_TOKEN = r'[0-9A-Za-z.\-]{1,6}'


def merge_relation_sequences(parts):
    """把 0 $\\leq$ t $\\leq$ 36 这种「文字与符号交替」的片段合并成一条公式。"""
    merged = []
    index = 0
    while index < len(parts):
        kind, value = parts[index]
        tail = re.search('(' + _SHORT_TOKEN + ')$', value) if kind == 'text' else None
        if (tail and index + 2 < len(parts)
                and parts[index + 1][0] == 'math' and _REL_ONLY.match(parts[index + 1][1])):
            pieces = [tail.group(1)]
            cursor = index + 1
            def to_text(value):
                for command, symbol in _SYMBOL_TEXT.items():
                    value = value.replace(command, symbol)
                return value.replace(' ', '')
            suffix = ''
            advanced = False
            while (cursor + 1 < len(parts) and parts[cursor][0] == 'math'
                   and _REL_ONLY.match(parts[cursor][1]) and parts[cursor + 1][0] == 'text'):
                head = re.match('(' + _SHORT_TOKEN + ')', parts[cursor + 1][1])
                if not head:
                    break
                pieces.append(to_text(parts[cursor][1]))
                pieces.append(head.group(1))
                suffix = parts[cursor + 1][1][head.end():]
                cursor += 2
                advanced = True
                if not (cursor < len(parts) and parts[cursor][0] == 'math'
                        and _REL_ONLY.match(parts[cursor][1])):
                    break
            if advanced:
                prefix = value[:tail.start()]
                suffix_text = suffix
                # 把紧挨着的括号一起并进公式，避免「t(」留在上行、区间跑到下行
                if prefix and prefix[-1] in '(（':
                    pieces.insert(0, prefix[-1])
                    prefix = prefix[:-1]
                if suffix_text and suffix_text[0] in ')）':
                    pieces.append(suffix_text[0])
                    suffix_text = suffix_text[1:]
                if prefix:
                    merged.append(('text', prefix))
                merged.append(('nobr', ''.join(pieces)))
                if suffix_text:
                    merged.append(('text', suffix_text))
                index = cursor
                continue
        merged.append((kind, value))
        index += 1
    return merged
def split_numeric_tokens(text: str):
    """把文本切成 [('text', ...) / ('math', ...)]，数值片段升级为公式。"""
    if not text:
        return []
    pieces = []
    cursor = 0
    for match in _TOKEN.finditer(text):
        token = match.group(1)
        if len(token) > 20 or any('\u4e00' <= ch <= '\u9fff' for ch in token):
            continue
        start, end = match.start(), match.end()
        # 紧邻的括号一并纳入，避免「（」留在上一行
        if start > cursor and text[start - 1] in '(（':
            start -= 1
            token = text[start] + token
        if end < len(text) and text[end] in ')）':
            token = token + text[end]
            end += 1
        if start > cursor:
            pieces.append(('text', text[cursor:start]))
        pieces.append(('nobr', token))
        cursor = end
    if cursor < len(text):
        pieces.append(('text', text[cursor:]))
    return pieces


def protect_numeric_tokens(text: str) -> str:
    """把 0≤t≤36 这类短片段包进公式定界符，让排版时不可拆分。"""
    if not text:
        return text

    def replace(match):
        token = match.group(1)
        if len(token) > 20 or any(ch >= '\u4e00' and ch <= '\u9fff' for ch in token):
            return token
        body = token
        for symbol, tex in _SYMBOL_TEX.items():
            body = body.replace(symbol, tex)
        delimiter = chr(36)
        return delimiter + body + delimiter

    return _TOKEN.sub(replace, text)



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
        if kind=='text':paragraph.add_run(normalize_export_text(value));continue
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


def pdf_field(text,images,root,style,*,max_width=430,max_height=220,
              max_inline_height=None,strict=False,renderer=None,allow_inline=True):
    from reportlab.platypus import Image,Paragraph,Spacer,KeepTogether
    flow=[]
    current = []
    flushed_paragraphs = 0
    inline_height = 0.0          # 本段行内图片的最大高度，用来撑开行距
    inline_descent = 0.0         # 行内图片相对基线下沉的最大值（valign 的绝对值）
    renderer = renderer or MathRenderer()
    def flush():
        nonlocal inline_height, inline_descent, flushed_paragraphs
        value = ''.join(current)
        if value.strip():
            # 行内公式/图片比正文高时，行距必须同步放大，否则下一行会压在图上
            base_leading = style.leading or style.fontSize
            if max_inline_height is not None:
                leading = base_leading          # 行内内容按上限缩过，行距保持恒定
            elif inline_height > base_leading:
                # 只有比正文行更高的行内内容才撑行距，避免整页被撑散
                leading = inline_height + 2 * inline_descent + 2
            else:
                leading = base_leading
            # 行内内容已按 max_inline_height 缩放，行距直接用算好的值，
            # 不让 autoLeading='max' 再按图片高度改行距（否则同一段答案行距忽大忽小）
            overrides = {'leading': leading}
            # 第一段用悬挂缩进（题号顶格），后续段（被图片/公式切断的续写）
            # 不能再缩第一行，否则「（5分）」这类尾巴会回到版心左边界
            if flushed_paragraphs > 0:
                overrides['firstLineIndent'] = 0
            paragraph_style = style.clone('math_' + style.name, **overrides)
            flow.append(Paragraph(value, paragraph_style))
            flushed_paragraphs += 1
        current.clear()
        inline_height = 0.0
        inline_descent = 0.0
    # 只在「非公式」文本里把 0≤t≤36 这类片段升级成公式片段，避免破坏已有 $...$
    parts = []
    for kind, value in rich_parts(text, images, strict=strict):
        if kind == 'text':
            parts.extend(split_numeric_tokens(value))
        else:
            parts.append((kind, value))
    parts = merge_relation_sequences(parts)
    for position,(kind,value) in enumerate(parts):
        if kind=='text':
            current.append(escape_with_fallback(value, style.fontName))
            continue
        if kind=='nobr':
            current.append('<nobr>' + escape_with_fallback(value, style.fontName) + '</nobr>')
            continue
        if kind in ('math', 'display'):
            try:
                formula = renderer.render(value, size=style.fontSize, display=kind == 'display',
                                          max_width=max_width - style.leftIndent - style.rightIndent)
            except ExportRenderError:
                if strict:
                    raise
                # 超预算：按顶层 +/- 拆段逐段渲染，仍不行的段退回可读纯文本
                piece_height = _append_split_math(renderer, value, style, max_width, current)
                if piece_height:
                    inline_height = max(inline_height, piece_height)
                    continue
                current.append(escape_with_fallback(plain_text(value), style.fontName))
                continue
            if kind == 'display':
                flush()
                flow.append(Image(BytesIO(formula.png), width=formula.width, height=formula.height, hAlign='LEFT'))
            else:
                width, height, baseline = _cap_inline(formula.width, formula.height,
                                                      formula.baseline, max_inline_height)
                encoded = base64.b64encode(formula.png).decode('ascii')
                current.append(f'<img src="data:image/png;base64,{encoded}" '
                               f'width="{width}" height="{height}" valign="{baseline}"/>')
                # 行内公式也可能比正文高（分式/矩阵），行距要跟着撑开
                inline_height = max(inline_height, height)
                inline_descent = max(inline_descent, abs(baseline))
            continue
        path=existing_image_path(Path(root),value)
        try:
            if path is None:raise ValueError('image unavailable')
            width,height=image_points(path)
            draw_width,draw_height=fit_image_size(width,height,max_width,max_height)
            # 行内小图（解析里以图片形式存的 1/2 分式就是这样）必须留在句子中，
            # 否则会 flush 段落，把「＝」和后面的文字挤到下一行。
            if allow_inline and _fits_inline(current, parts, position, draw_width, draw_height, style, max_width):
                draw_width, draw_height, _ = _cap_inline(draw_width, draw_height, 0.0, max_inline_height)
                inline_height = max(inline_height, draw_height)
                inline_descent = max(inline_descent, abs((draw_height - style.fontSize) / 2))
                encoded = base64.b64encode(path.read_bytes()).decode('ascii')
                valign = -(draw_height - style.fontSize) / 2
                current.append('<img src="data:image/png;base64,' + encoded + '" '
                               + 'width="%.2f" height="%.2f" valign="%.2f"/>' % (draw_width, draw_height, valign))
                continue
            flush()
            image=Image(str(path),width=draw_width,height=draw_height,hAlign='LEFT')
            # Keep a short option label on the same page as its picture.
            # 段落里已经有行内公式/图片时不要再包 KeepTogether：它按子项高度求和，
            # 算不到行内图片的负 valign，会让下一段压上来。
            previous = flow[-1] if flow and isinstance(flow[-1], Paragraph) else None
            has_inline = previous is not None and '<img' in getattr(previous, 'text', '')
            if previous is not None and not has_inline and len(previous.getPlainText()) < 100:
                flow[-1]=KeepTogether([previous,image])
            else:flow.append(image)
            flow.append(Spacer(1,4))
        except Exception as exc:
            if strict:raise ExportRenderError('image_rendering') from exc
            flow.append(Paragraph('[图片不可用]',style))
    flush()
    return flow

def _cap_inline(width, height, baseline, max_inline_height):
    """行内图片按上限等比缩放；返回 (宽, 高, 基线偏移)。"""
    if max_inline_height is None or height <= max_inline_height or height <= 0:
        return width, height, baseline
    factor = max_inline_height / height
    return width * factor, height * factor, baseline * factor


def _append_split_math(renderer, source, style, max_width, current):
    """把超长公式按顶层 +/- 拆段渲染；返回这些段的最大高度（0 表示没处理）。"""
    pieces = split_top_level(source)
    if len(pieces) < 2:
        return 0.0
    inner_width = max_width - style.leftIndent - style.rightIndent
    tallest = 0.0
    for piece in pieces:
        try:
            formula = renderer.render(piece, size=style.fontSize, display=False, max_width=inner_width)
        except ExportRenderError:
            current.append(escape_with_fallback(plain_text(piece), style.fontName))
            continue
        tallest = max(tallest, formula.height)
        encoded = base64.b64encode(formula.png).decode('ascii')
        current.append('<img src="data:image/png;base64,' + encoded + '" '
                       + 'width="%.2f" height="%.2f" valign="%s"/>'
                       % (formula.width, formula.height, formula.baseline))
    return tallest


def _fits_inline(current, parts, position, draw_width, draw_height, style, max_width):
    """判断图片能否作为行内图片塞进当前段落。

    条件：① 同一行内图片前后都有文字；② 高度不超过三倍行距；③ 宽度不超过三倍字号。

    ③ 是给「示意图」设的门槛：只有 1/2 分式那种又窄又小的图才配内联。像
    「Diagram {{img:0}}」里的 72×36pt 示意图虽然"高度"没超过三倍行距，但它是
    正文要引用的图，内联后会被 max_inline_height 压到 15.5pt 高（31pt 宽），
    破坏"导出保持图片物理尺寸"的契约（test_export_image_resolution）。分式
    图宽 ≈ 10pt，远小于 3×字号（31.5pt），仍然内联。

    调用方可以整体关闭内联（allow_inline=False）：选项字段必须保持
    「标签段 + 图块」的上下结构，否则 30pt 的选项图会以负 valign 向基线上下
    撑开、顶部溢出标签行（实测 11.4pt）。
    """
    if draw_height > (style.leading or style.fontSize) * 3:
        return False
    if draw_width > (style.fontSize or 11) * 3:
        return False
    before = ''.join(current)
    same_line_before = before.rsplit('\n', 1)[-1].strip() != ''
    after_text = ''
    if position + 1 < len(parts) and parts[position + 1][0] == 'text':
        after_text = parts[position + 1][1]
    same_line_after = after_text.lstrip(' ').split('\n')[0].strip() != ''
    if not (same_line_before or same_line_after):
        return False
    return draw_height <= max_width


def option_rows(options, images, root, style, *, max_width, max_height, renderer=None):
    """把选项按实测宽度打包成若干行（对齐参考卷的习惯）。

    规则：按 A/B/C/D 顺序贪心放入当前行，放不下就换行；行内选项左对齐、
    列宽均分。短选项通常一行 4 个，长选项一行 2 个，更长的落到 1 个。
    含图或公式渲染失败的选项退化为每行 1 个，避免把图挤进格子。
    """
    from reportlab.platypus import Table, TableStyle, Paragraph

    entries = []
    for index, option in enumerate(options or []):
        labelled = labelled_option(option, index)
        flow = pdf_field(labelled, images, root, style,
                         max_width=max_width, max_height=max_height, renderer=renderer,
                         allow_inline=False)
        pictures = _collect_pictures(flow)
        entries.append({
            "flow": flow,
            "width": _estimate_text_width(labelled, style),
            "has_picture": bool(pictures),
        })

    if not entries:
        return []

    # 含图选项不参与并排：图片被 KeepTogether 包着，塞进表格单元格会报
    # 「too large on page」；直接按原有顺序平铺，每个选项一行。
    if any(entry["has_picture"] for entry in entries):
        flat = []
        for entry in entries:
            flat.extend(entry["flow"])
        return flat
    else:
        # 长选项（超过版心 26%）一批只放 2 个，短选项最多放 4 个
        max_columns = 2 if any(entry["width"] > max_width * 0.20 for entry in entries) else 4
        rows, current, current_width = [], [], 0.0
        gap = 8.0
        for entry in entries:
            added = entry["width"] + (gap if current else 0)
            if current and (current_width + added > max_width or len(current) >= max_columns):
                rows.append(current)
                current, current_width = [entry], entry["width"]
            else:
                current.append(entry)
                current_width += added
        if current:
            rows.append(current)

    flowables = []
    for row in rows:
        columns = len(row)
        cell_width = max_width / columns
        table = Table([[entry["flow"] for entry in row]], colWidths=[cell_width] * columns)
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8 if columns > 1 else 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        flowables.append(table)
    return flowables


def _estimate_text_width(text, style):
    """估算一段选项的打印宽度（报告 Paragraph 的实际自然宽度取不到）。"""
    size = float(getattr(style, "fontSize", 11) or 11)
    # 公式按内容长度近似：去掉 $ / \( \) 等定界符，命令名保留长度
    plain = re.sub(r"[$\\]|_{2,}|\^", "", text or "")
    total = 0.0
    for char in plain:
        if char == " ":
            total += size * 0.30
        elif ord(char) > 0x2E80:
            total += size * 1.0
        else:
            total += size * 0.55
    return total * 1.04


def _collect_pictures(flow):
    found = []
    for item in flow:
        name = type(item).__name__
        if name == "Image":
            found.append(item)
        elif name == "KeepTogether":
            found.extend(_collect_pictures(getattr(item, "_content", [])))
    return found