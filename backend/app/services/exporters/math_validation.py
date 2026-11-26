"""Validate source and MathML before the font renderer can assemble glyphs."""
import math
import re
import xml.etree.ElementTree as ET

from .render_error import ExportRenderError

MAX_CHARS, MAX_DEPTH, MAX_NODES = 4096, 32, 1024
TOKENS = {'mi', 'mn', 'mo', 'mtext'}
TAGS = TOKENS | {'math', 'mrow', 'mfrac', 'msqrt', 'mroot', 'msub', 'msup',
                 'msubsup', 'none', 'mover', 'munder', 'munderover', 'mtable',
                 'mtr', 'mtd', 'mstyle', 'mspace', 'mfenced', 'menclose', 'mphantom', 'mpadded'}
DIMENSIONS = {'width', 'height', 'depth', 'lspace', 'rspace', 'voffset',
              'rowspacing', 'columnspacing', 'linethickness', 'mathsize', 'minsize', 'maxsize'}
ATTRIBUTES = DIMENSIONS | {'display', 'displaystyle', 'scriptlevel', 'mathvariant',
                          'columnalign', 'equalrows', 'equalcolumns', 'stretchy',
                          'fence', 'separator', 'form', 'accent', 'accentunder',
                          'notation', 'open', 'close', 'separators'}
ARITY = {'mfrac': 2, 'mroot': 2, 'msub': 2, 'msup': 2, 'msubsup': 3,
         'mover': 2, 'munder': 2, 'munderover': 3}
MANUAL_DIMENSIONS = re.compile(
    r'\\(?:raise|lower|raisebox|hspace|vspace|kern|mkern|mskip|hskip|vskip|rule|smash)\b')
LENGTH = re.compile(r'([+-]?(?:\d+(?:\.\d*)?|\.\d+))(pt|px|em|ex|mu|cm|mm|in|pc|%)?')
MATH_SPACES = {
    prefix + name + 'mathspace': sign * numerator / 18
    for prefix, sign in (('', 1), ('negative', -1))
    for numerator, name in enumerate(('veryverythin', 'verythin', 'thin', 'medium',
                                      'thick', 'verythick', 'veryverythick'), 1)
}


def length_points(value, size):
    if value in MATH_SPACES:
        return MATH_SPACES[value] * size
    if value in ('thin', 'medium', 'thick'):
        return 1.
    match = LENGTH.fullmatch(value)
    if not match:
        raise ExportRenderError('formula_rendering')
    number, unit = float(match[1]), match[2] or 'pt'
    factor = {'pt': 1, 'px': .75, 'em': size, 'ex': size / 2, 'mu': size / 18,
              'cm': 72 / 2.54, 'mm': 72 / 25.4, 'in': 72, 'pc': 12, '%': size / 100}[unit]
    points = number * factor
    if not math.isfinite(points):
        raise ExportRenderError('formula_budget')
    return points


def validate_attributes(node, size):
    if set(node.attrib) - ATTRIBUTES or any(len(value) > 128 for value in node.attrib.values()):
        raise ExportRenderError('formula_rendering')
    for name, value in node.attrib.items():
        if name in DIMENSIONS:
            values = value.split()
            if not values or len(values) > 32:
                raise ExportRenderError('formula_budget')
            for item in values:
                if '%' in item and name != 'mathsize':
                    raise ExportRenderError('formula_rendering')
                points = length_points(item, size)
                maximum = 48 if name == 'mathsize' else 24 if name.endswith('spacing') else 8 if name == 'linethickness' else 256
                if abs(points) > maximum:
                    raise ExportRenderError('formula_budget')
        elif name == 'scriptlevel' and (not value.isdigit() or int(value) > 8):
            raise ExportRenderError('formula_budget')


def estimated_extent(node, size):
    """Conservative cheap bounds also cover nested fractions and wide accents."""
    tag = node.tag.split('}')[-1]
    if tag in TOKENS:
        return len(node.text or '') * size * 2, size * 2
    children = [estimated_extent(child, size) for child in node]
    widths, heights = [item[0] for item in children], [item[1] for item in children]
    width, height = sum(widths), max(heights, default=0)
    if tag in ('mfrac', 'mroot', 'msqrt', 'mover', 'munder', 'munderover', 'msub', 'msup', 'msubsup'):
        width = max(widths, default=0) + size
        height = sum(heights) + size
        if tag in ('msub', 'msup', 'msubsup'):
            width = sum(widths)
    if tag == 'mtable':
        width = max(widths, default=0) + 24 * max((len(row) - 1 for row in node), default=0)
        height = sum(heights) + 24 * max(0, len(node) - 1)
    if tag in ('mspace', 'mpadded'):
        width += abs(length_points(node.get('width', '0'), size))
        height += sum(abs(length_points(node.get(name, '0'), size)) for name in ('height', 'depth', 'voffset'))
    if width > 1024 or height > 400:
        raise ExportRenderError('formula_budget')
    return width, height


def checked_mathml(source, display, size=11):
    from ziamath.tex import tex2mml
    if len(source) > MAX_CHARS:
        raise ExportRenderError('formula_budget')
    # The converter can partially consume manually specified units; refuse
    # those commands, even when the resulting truncated number looks safe.
    if MANUAL_DIMENSIONS.search(source):
        raise ExportRenderError('formula_rendering')
    depth = 0
    for match in re.finditer(r'\\.|[{}]', source):
        if match.group() == '{':
            depth += 1
            if depth > MAX_DEPTH:
                raise ExportRenderError('formula_budget')
        elif match.group() == '}':
            depth -= 1
            if depth < 0:
                raise ExportRenderError('formula_rendering')
    if depth or not source.strip():
        raise ExportRenderError('formula_rendering')
    element = ET.fromstring(tex2mml(source, inline=not display))
    count, stack, largest_size = 0, [(element, 0)], size
    while stack:
        node, level = stack.pop()
        count += 1
        tag = node.tag.split('}')[-1]
        if count > MAX_NODES or level > MAX_DEPTH or (tag in ('mtable', 'mtr') and len(node) > 32):
            raise ExportRenderError('formula_budget')
        if (tag not in TAGS or (tag in TOKENS and len(node))
                or (tag in ARITY and len(node) != ARITY[tag])
                or re.search(r'\\[A-Za-z]', node.text or '')):
            raise ExportRenderError('formula_rendering')
        if tag in ('mtable', 'mtr'):
            expected = 'mtr' if tag == 'mtable' else 'mtd'
            if any(child.tag.split('}')[-1] != expected for child in node):
                raise ExportRenderError('formula_rendering')
        # The pinned converter emits columnspacing="" for an aligned table
        # with one column. There is no gap to size in that case; omit only
        # this unused attribute, retaining every other structural/budget check.
        if (tag == 'mtable' and node.get('columnspacing') == '' and len(node)
                and all(len(row) == 1 for row in node)):
            del node.attrib['columnspacing']
        validate_attributes(node, size)
        if 'mathsize' in node.attrib:
            largest_size = max(largest_size, length_points(node.attrib['mathsize'], size))
        stack.extend((child, level + 1) for child in node)
    estimated_extent(element, largest_size)
    return element
