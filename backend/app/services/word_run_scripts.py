"""Preserve mathematical scripts and visible answer lines from Word run styles."""
import re
from docx.enum.text import WD_UNDERLINE
from docx.oxml.ns import qn
from app.exceptions import BadRequestError
from app.services.omml_math import SYMBOLS


SPACE_UNDERLINES = {style.xml_value for style in WD_UNDERLINE
                    if style not in (WD_UNDERLINE.INHERITED, WD_UNDERLINE.NONE, WD_UNDERLINE.WORDS)}
# XML 1.0 excludes these three control characters. They mark the original
# space widths until we know whether a run is within a multi-run TeX span.
_SPACES = ' \u00a0\u3000'
_PENDING = '\x01\x02\x03'
_MARK_SPACE = str.maketrans(_SPACES, _PENDING)
_SOURCE_SPACE = str.maketrans(_PENDING, _SPACES)
_ANSWER_LINE = str.maketrans(_PENDING, '___')

# 语料实测（78 份首失败件、261 次被拒 run）：上下标位置上的内容分两类。
# 一类可以安全写成数学：可打印 ASCII（TeX 活性字符由 _script_text 转义）、
# SYMBOLS 已验证的符号、′ 撇号、– － 两种减号；
# 另一类没有已验证的数学写法：中文标签（"矩形""梯形ACC′B′"）、全角标点
# （．３＝，）、▱ □ 弯引号、货币符等。后者逐字保留为普通文字，只放弃位置。
_SCRIPT_ASCII = re.compile(r'[ -~]')
_TEX_ACTIVE = set('{}\\%#&_$')
_SCRIPT_EXTRA = {'′': r'\prime ', '–': '-', '－': '-'}


def _script_text(text: str) -> str:
    """按已验证的映射渲染上下标内容；不解释源文本里的 TeX 命令。"""
    return ''.join(
        _SCRIPT_EXTRA.get(c) or SYMBOLS.get(c) or ('\\' + c if c in '{}%#$&_\\' else c)
        for c in text)


class WordRunScripts:
    @staticmethod
    def append(parts, rendered):
        """Keep the base in the same artwork; a cropped empty base loses its baseline."""
        marker, value = re.fullmatch(r'\\\(\{\}([\^_])\{(.*)\}\\\)', rendered).groups()
        if parts:
            prior = re.fullmatch(r'\\\(\{([^{}]*)\}((?:[\^_]\{[^{}]*\})+)\\\)', parts[-1])
            if prior:
                base, suffixes = prior.groups()
                scripts = re.findall(r'([\^_])\{([^{}]*)\}', suffixes)
                if len(scripts) != 1 or scripts[0][0] != marker:
                    raise BadRequestError('Word连续上下标位置交错；请转为原生公式后导入')
                payload = scripts[0][1] + value
                if len(payload) > 1024:
                    raise BadRequestError('Word上下标长度超过上限；请转为原生公式后导入')
                parts[-1] = r'\({' + base + '}' + marker + '{' + payload + r'}\)'
                return
            match = re.search(r'(\([A-Za-z0-9+\-=,./ ]+\)|\[[A-Za-z0-9+\-=,./ ]+\]|[A-Za-z0-9])$', parts[-1])
            if match:
                base = match[1]
                parts[-1] = parts[-1][:match.start()]
                parts.append(r'\({' + base + '}' + marker + '{' + value + r'}\)')
                return
        parts.append(rendered)

    def __init__(self, document):
        self.has_answer_lines = False
        self.degraded = 0
        self.styles = {}
        self.cache = {}
        self.defaults = document.styles.element.find(qn('w:docDefaults'))
        self.paragraph_default = None
        for style in document.styles.element.findall(qn('w:style')):
            self.styles.setdefault(style.get(qn('w:styleId')), []).append(style)
            if (style.get(qn('w:type')) == 'paragraph'
                    and style.get(qn('w:default')) in ('1', 'true', 'on')):
                self.paragraph_default = style.get(qn('w:styleId'))

    @staticmethod
    def _value(properties, tag):
        values = properties.findall(qn(tag)) if properties is not None else []
        if len(values) > 1:
            raise BadRequestError('Word文字格式定义重复；请修正文档后导入')
        if not values:
            return None
        value = values[0].get(qn('w:val'))
        if tag == 'w:vertAlign' and value not in ('baseline', 'superscript', 'subscript'):
            raise BadRequestError('Word上下标格式未知；请转为原生公式后导入')
        if tag == 'w:vanish' and value is None:
            return 'true'
        return value

    def _style(self, key, tag, seen=()):
        if key is None:
            return None
        if key in seen or len(seen) >= 32:
            raise BadRequestError('Word上下标样式继承无效；请修正文档后导入')
        if (key, tag) in self.cache:
            return self.cache[key, tag]
        definitions = self.styles.get(key, [])
        if len(definitions) != 1:
            raise BadRequestError('Word上下标样式缺失或重复；请修正文档后导入')
        style = definitions[0]
        value = self._value(style.find(qn('w:rPr')), tag)
        if value is None:
            parent = style.find(qn('w:basedOn'))
            value = self._style(parent.get(qn('w:val')), tag, (*seen, key)) if parent is not None else None
        self.cache[key, tag] = value
        return value

    def _effective(self, run, tag):
        properties = run.find(qn('w:rPr'))
        value = self._value(properties, tag)
        if value is None and properties is not None:
            style = properties.find(qn('w:rStyle'))
            value = self._style(style.get(qn('w:val')), tag) if style is not None else None
        if value is None:
            paragraph = next((p for p in run.iterancestors() if p.tag == qn('w:p')), None)
            props = paragraph.find(qn('w:pPr')) if paragraph is not None else None
            style = props.find(qn('w:pStyle')) if props is not None else None
            value = self._style(style.get(qn('w:val')) if style is not None else self.paragraph_default, tag)
        if value is None and self.defaults is not None:
            props = self.defaults.find(qn('w:rPrDefault'))
            value = self._value(props.find(qn('w:rPr')) if props is not None else None, tag)
        return value

    def finish_answer_lines(self, paragraphs):
        if not self.has_answer_lines:
            return paragraphs
        from app.services.exporters.math_segments import math_spans

        marked = '\n'.join(paragraphs)
        source = marked.translate(_SOURCE_SPACE)
        parts, offset = [], 0
        for _, start, end, _ in math_spans(source):
            parts.append(marked[offset:start].translate(_ANSWER_LINE))
            parts.append(source[start:end])
            offset = end
        parts.append(marked[offset:].translate(_ANSWER_LINE))
        rendered = ''.join(parts)
        # Both translations preserve length, including spaces inside formulas.
        # Keep paragraph boundaries distinct from soft line breaks within a run.
        result, offset = [], 0
        for paragraph in paragraphs:
            end = offset + len(paragraph)
            result.append(rendered[offset:end])
            offset = end + 1
        return result

    def render(self, run, text):
        if not text:
            return text, False
        value = self._effective(run, 'w:vertAlign')
        if value in (None, 'baseline'):
            # A separate, underlined space span is the writable part of many
            # worksheets. Preserve it in plain text before whitespace is trimmed.
            if (re.fullmatch('[ \u00a0\u3000]+', text) and self._effective(run, 'w:u') in SPACE_UNDERLINES
                    and self._effective(run, 'w:vanish') in (None, '0', 'false', 'off')):
                self.has_answer_lines = True
                return text.translate(_MARK_SPACE), False
            return text, False
        # Never interpret source text as TeX commands, or flatten a script
        # whose characters do not yet have a verified math representation.
        if len(text) > 256 or any(ord(c) < 32 for c in text):
            raise BadRequestError('Word上下标文字暂不支持；请转为原生公式后导入')
        if any(c in _TEX_ACTIVE for c in text):
            # TeX 活性字符出现在上下标里，说明源文档把排版控制当成了内容；
            # 既不能当公式转义，也不能降级成普通文字后假装含义不变。
            raise BadRequestError('Word上下标文字暂不支持；请转为原生公式后导入')
        if any(not _SCRIPT_ASCII.fullmatch(c) and c not in SYMBOLS and c not in _SCRIPT_EXTRA
               for c in text):
            # 降级不是静默丢弃：字符一字不少地留在原位，只放弃上下标位置，
            # 计数经 extraction.warnings 显式交给人工核对。不生成 \text{}，
            # 因为 append() 的合并正则 [\^_]\{[^{}]*\} 不接受嵌套花括号，
            # 会误报"连续上下标位置交错"。
            self.degraded += 1
            return text, False
        marker = '^' if value == 'superscript' else '_'
        return r'\({}' + marker + '{' + _script_text(text) + r'}\)', True
