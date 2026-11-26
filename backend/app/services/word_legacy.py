"""Word 旧式对象的可显示预览与兼容分支选择；不解释/执行 OLE。"""
from fractions import Fraction
import math
import re

from docx.oxml.ns import qn

from app.exceptions import BadRequestError
from app.services.image_validation import validate_image

VML_IMAGE = '{urn:schemas-microsoft-com:vml}imagedata'
MC = '{http://schemas.openxmlformats.org/markup-compatibility/2006}'
WP = '{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}'
_DRAWING_EXTENSIONS = {
    'http://schemas.microsoft.com/office/word/2010/wordprocessingGroup',
    'http://schemas.microsoft.com/office/word/2010/wordprocessingShape',
}


def select_alternative(element):
    # Prefer only extensions with an actual complete extraction path.
    for choice in element.findall(MC + 'Choice'):
        requires = choice.get('Requires', '').split()
        if requires and all(choice.nsmap.get(prefix) == qn('m:oMath').split('}')[0][1:]
                            for prefix in requires):
            return choice
        if (requires and all(choice.nsmap.get(prefix) in _DRAWING_EXTENSIONS for prefix in requires)
                and next(choice.iter('{http://schemas.microsoft.com/office/word/2010/wordprocessingGroup}wgp'),None) is not None):
            return choice
    fallback = element.find(MC + 'Fallback')
    if fallback is not None:
        return fallback
    raise BadRequestError('Word兼容对象没有可读取的预览；请在Word中转为原生公式或PNG图片后导入')


def image_references(element):
    """按 XML 顺序读取 DrawingML/VML 引用；只遍历选定分支，避免重复。"""
    for rel_id, legacy, _ in image_sources(element):
        yield rel_id, legacy


def image_sources(element):
    """Include the exact occurrence node; a shared relationship may have many sizes."""
    if element.tag == MC + 'AlternateContent':
        yield from image_sources(select_alternative(element))
    elif element.tag == qn('a:blip'):
        yield element.get(qn('r:embed')) or element.get(qn('r:link')), False, element
    elif element.tag == VML_IMAGE:
        yield element.get(qn('r:id')), True, element
    else:
        for child in element:
            yield from image_sources(child)


def _display_size(element):
    if element is None:
        return None
    from app.services.word_metafile import METAFILE_DPI
    for parent in element.iterancestors():
        if parent.tag in (WP + 'inline', WP + 'anchor'):
            extent = parent.find(WP + 'extent')
            if extent is None:
                return None
            values = [extent.get(name, '').strip() for name in ('cx', 'cy')]
            if any(len(value) > 20 or not re.fullmatch(r'\+?\d+', value) or int(value) <= 0 for value in values):
                return None
            return tuple(math.ceil(Fraction(int(value) * METAFILE_DPI, 914400)) for value in values)
        if parent.tag == '{urn:schemas-microsoft-com:vml}shape':
            declarations = {}
            for part in parent.get('style', '').lower().split(';'):
                if ':' in part:
                    name, value = part.split(':', 1)
                    declarations[name.strip()] = value.strip()
            result = []
            for name in ('width', 'height'):
                value = declarations.get(name, '')
                match = re.fullmatch(r'(\d+(?:\.\d*)?|\.\d+)\s*(pt|pc|in|cm|mm|px)', value) if len(value) <= 64 else None
                if not match:
                    return None
                factor = {'pt': Fraction(1,72), 'pc': Fraction(1,6), 'in': Fraction(1),
                          'cm': Fraction(50,127), 'mm': Fraction(5,127), 'px': Fraction(1,96)}[match[2]]
                pixels = Fraction(match[1]) * factor * METAFILE_DPI
                if pixels <= 0:
                    return None
                result.append(math.ceil(pixels))
            return tuple(result)
    return None


def read_preview(part, rel_id, metafile_renderer, source_element=None):
    relation = part.rels.get(rel_id)
    if relation is None or relation.is_external or not relation.reltype.endswith('/image'):
        raise BadRequestError('Word图片预览关系缺失或为外部链接；请将图片嵌入文档后导入')
    data = relation.target_part.blob
    from app.services.word_metafile import is_standard_wmf
    if is_standard_wmf(data):
        return metafile_renderer.render(data, size_hint=_display_size(source_element)), True
    if (relation.target_part.content_type in ('image/x-wmf', 'image/x-emf', 'image/wmf', 'image/emf')
            or data.startswith(b'\xd7\xcd\xc6\x9a')
            or data[:4] == b'\x01\x00\x00\x00' and data[40:44] == b' EMF'):
        return metafile_renderer.render(data), True
    validate_image(data)
    return data, False
