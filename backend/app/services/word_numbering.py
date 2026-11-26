"""将 Word 编号属性还原为可见标签；不猜测未知编号格式。"""
import re

from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT

from app.exceptions import BadRequestError
from app.services.question_blocks import START

_FULLWIDTH_DIGITS = str.maketrans('0123456789', '０１２３４５６７８９')
_CHINESE_DIGITS = '○一二三四五六七八九'
_CHINESE_FORMATS = {'chineseCounting', 'taiwaneseCounting', 'chineseCountingThousand', 'taiwaneseCountingThousand', 'ideographDigital', 'taiwaneseDigital'}
_CIRCLE_LIMITS = {'decimalEnclosedCircle': 20, 'decimalEnclosedCircleChinese': 10}


def _value(element, name, default=None):
    child = element.find(qn('w:' + name)) if element is not None else None
    return child.get(qn('w:val'), default) if child is not None else default


def _number_key(value):
    """数字 ID 按值比较；用字符串归一化避免超长整数转换。"""
    if value is not None and re.fullmatch(r'[+-]?[0-9]+', value.strip()):
        text = value.strip()
        digits = text.lstrip('+-').lstrip('0') or '0'
        return ('-' if text.startswith('-') and digits != '0' else '') + digits
    return value


def _number_index(root, tag, attribute):
    index = {}
    for element in root:
        if element.tag == qn('w:' + tag):
            key = _number_key(element.get(qn('w:' + attribute)))
            if key is not None:
                index.setdefault(key, []).append(element)
    return index


def _number_definition(index, value, name):
    # 缺失引用不能命中另一个缺失 ID；仅对实际引用的定义检查唯一性。
    matches = index.get(_number_key(value), []) if value not in (None, '') else []
    if len(matches) > 1:
        raise BadRequestError(f'Word 自动编号 {name} ID 定义重复；请将编号转为文字后导入')
    return matches[0] if matches else None


def _format(value, kind):
    if kind == 'taiwaneseDigital' and 0 <= value <= 9999:
        return ''.join(_CHINESE_DIGITS[int(digit)] for digit in str(value))
    if kind == 'ideographDigital' and 0 <= value <= 9999:
        return ''.join('〇一二三四五六七八九'[int(digit)] for digit in str(value))
    if ((kind == 'chineseCountingThousand' and 0 <= value <= 9999)
            or (kind == 'taiwaneseCountingThousand' and 1 <= value <= 999)):
        # 繁体标准用“零”；零值及千位缺位待原生样本，不能沿用简体范围。
        zero = '零' if kind == 'taiwaneseCountingThousand' else '〇'
        # 仅10–19省略开头的“一”。
        if value == 0:
            return '〇'
        result = ''
        pending_zero = False
        for place, unit in ((1000, '千'), (100, '百'), (10, '十'), (1, '')):
            digit = value // place % 10
            if digit:
                if pending_zero:
                    result += zero
                result += ('' if place == 10 and digit == 1 and not result else _CHINESE_DIGITS[digit]) + unit
                pending_zero = False
            elif result:
                pending_zero = True
        return result
    if kind in ('chineseCounting', 'taiwaneseCounting') and 0 <= value <= 9999:
        # 此格式从100起逐位显示，零是U+25CB；不是chineseCountingThousand。
        if value == 0 or value >= 100:
            return ''.join(_CHINESE_DIGITS[int(digit)] for digit in str(value))
        tens, ones = divmod(value, 10)
        prefix = (_CHINESE_DIGITS[tens] if tens > 1 else '') + '十' if tens else ''
        return prefix + (_CHINESE_DIGITS[ones] if ones else '')
    if kind == 'decimal':
        return str(value)
    if kind in ('decimalFullWidth', 'decimalHalfWidth') and value >= 0:
        digits = str(value)
        return digits.translate(_FULLWIDTH_DIGITS) if kind == 'decimalFullWidth' else digits
    if kind == 'decimalZero':
        return str(value).zfill(2)
    if kind in _CIRCLE_LIMITS and 0 <= value <= 9999:
        return chr(0x2460 + value - 1) if 1 <= value <= _CIRCLE_LIMITS[kind] else str(value)
    if kind in ('upperLetter', 'lowerLetter') and value > 0:
        result = ''
        while value:
            value, remainder = divmod(value - 1, 26)
            result = chr(65 + remainder) + result
        return result if kind == 'upperLetter' else result.lower()
    if kind in ('upperRoman', 'lowerRoman') and 0 < value < 4000:
        result = ''
        for amount, symbol in ((1000, 'M'), (900, 'CM'), (500, 'D'), (400, 'CD'),
                               (100, 'C'), (90, 'XC'), (50, 'L'), (40, 'XL'),
                               (10, 'X'), (9, 'IX'), (5, 'V'), (4, 'IV'), (1, 'I')):
            count, value = divmod(value, amount)
            result += symbol * count
        return result if kind == 'upperRoman' else result.lower()
    raise BadRequestError(f'不支持的 Word 自动编号格式 {kind}；请将编号转为文字后导入')


class WordNumbering:
    """每份文档单独维护 numId/层级计数，解析直属及样式继承的 numPr。"""

    def __init__(self, document):
        try:
            # numbering_part 属性会在无编号部件时尝试创建，python-docx 尚未实现；
            # 提取只读已有关系，无自动编号的合法文档不应被拒绝。
            root = document.part.part_related_by(RT.NUMBERING).element
        except KeyError:
            root = ()
        self.nums = _number_index(root, 'num', 'numId')
        self.abstracts = _number_index(root, 'abstractNum', 'abstractNumId')
        self.styles = {}
        for element in document.styles.element:
            if element.tag == qn('w:style'):
                style_id = element.get(qn('w:styleId'))
                if style_id is not None:
                    self.styles.setdefault(style_id, []).append(element)
        self.counters = {}

    def _style_definition(self, style_id):
        # styleId 是文本标识，不沿用数字 ID 的归一化规则。
        matches = self.styles.get(style_id, []) if style_id not in (None, '') else []
        if len(matches) > 1:
            raise BadRequestError('Word 自动编号样式 ID 定义重复；请修正文档样式后导入')
        return matches[0] if matches else None

    def _properties(self, paragraph):
        # numId 沿样式继承；样式中的 ilvl 按 OOXML 忽略，由 pStyle 关联层级。
        # 只有段落直属 ilvl 可以显式覆盖关联层级，同时保留继承的 numId。
        styles = []
        seen = set()
        # 先检查原始引用，避免 python-docx 选中错误类型后退回默认样式而掩盖重复。
        self._style_definition(_value(paragraph._p.find(qn('w:pPr')), 'pStyle'))
        style = paragraph.style
        while style is not None:
            self._style_definition(style.style_id)
            if style.style_id in seen:
                raise BadRequestError('Word 自动编号样式存在循环引用')
            seen.add(style.style_id)
            styles.append(style.element)
            self._style_definition(_value(style.element, 'basedOn'))
            style = style.base_style
        properties = {}
        for element in [*reversed(styles), paragraph._p]:
            ppr = element.find(qn('w:pPr'))
            numpr = ppr.find(qn('w:numPr')) if ppr is not None else None
            if numpr is not None:
                for name in ('numId', 'ilvl'):
                    if name == 'ilvl' and element is not paragraph._p:
                        continue
                    value = _value(numpr, name)
                    if value is not None:
                        properties[name] = value
        return properties

    def _style_num_id(self, style_id):
        style = self._style_definition(style_id)
        if style is None or style.get(qn('w:type')) != 'numbering':
            raise BadRequestError('Word 自动编号样式缺失或类型错误；请将编号转为文字后导入')
        # OOXML 编号样式忽略 basedOn；不得借用父样式 numId 猜测题号。
        ppr = style.find(qn('w:pPr'))
        numpr = ppr.find(qn('w:numPr')) if ppr is not None else None
        num_id = _number_key(_value(numpr, 'numId'))
        if num_id in (None, '0'):
            raise BadRequestError('Word 自动编号样式无有效编号定义；请将编号转为文字后导入')
        return num_id

    def _levels(self, num_id):
        # 引用只解析定义；计数始终按段落实际 numId 保存，避免多个实例串号。
        chain = []
        seen = set()
        while True:
            if num_id in seen:
                raise BadRequestError('Word 自动编号定义存在循环引用')
            if len(seen) >= 128:
                raise BadRequestError('Word 自动编号定义引用层数超过限制')
            seen.add(num_id)
            num = _number_definition(self.nums, num_id, 'numId')
            abstract = _number_definition(self.abstracts, _value(num, 'abstractNumId'), 'abstractNumId')
            if num is None or abstract is None:
                raise BadRequestError('Word 自动编号定义缺失；请将编号转为文字后导入')
            chain.append(num)
            link = abstract.find(qn('w:numStyleLink'))
            if link is None:
                break
            num_id = self._style_num_id(link.get(qn('w:val')))
        levels = {}
        for element in abstract.findall(qn('w:lvl')):
            index = int(element.get(qn('w:ilvl')))
            if index in levels:
                raise BadRequestError('Word 自动编号层级定义重复；请将编号转为文字后导入')
            levels[index] = (element, None)
        # 从来源到当前实例叠加；完整层级替换会取代来源的起始值，空覆盖不清空它。
        for num in reversed(chain):
            overridden = set()
            for override in num.findall(qn('w:lvlOverride')):
                index = int(override.get(qn('w:ilvl')))
                if index in overridden:
                    raise BadRequestError('Word 自动编号层级覆盖重复；请将编号转为文字后导入')
                overridden.add(index)
                replacement = override.find(qn('w:lvl'))
                inherited_level, inherited_start = levels.get(index, (None, None))
                level = replacement if replacement is not None else inherited_level
                default_start = None if replacement is not None else inherited_start
                levels[index] = (level, _value(override, 'startOverride', default_start))
        return levels

    def label(self, paragraph):
        properties = self._properties(paragraph)
        num_id = _number_key(properties.get('numId'))
        if num_id in (None, '0'):
            return ''
        try:
            levels = self._levels(num_id)
            implicit_level = 0
            if 'ilvl' not in properties:
                style = paragraph.style
                while style is not None:
                    matches = [at for at, (element, _) in levels.items()
                               if _value(element, 'pStyle') == style.style_id]
                    if len(matches) > 1:
                        raise BadRequestError('Word 自动编号样式关联多个层级；请将编号转为文字后导入')
                    if matches:
                        implicit_level = matches[0]
                        break
                    style = style.base_style
            index = int(properties.get('ilvl', implicit_level))
            level, override_start = levels[index]
            if level is None or not 0 <= index <= 8:
                raise ValueError('missing level')
            counters = self.counters.setdefault(num_id, {})

            def start(at):
                element, override = levels[at]
                return int(override if override is not None else _value(element, 'start', '0'))

            counters[index] = counters[index] + 1 if index in counters else start(index)
            for deeper in list(counters):
                if deeper <= index:
                    continue
                restart = int(_value(levels[deeper][0], 'lvlRestart', str(deeper)))
                if restart and index == restart - 1:
                    del counters[deeper]
            kind = _value(level, 'numFmt', 'decimal')
            template = _value(level, 'lvlText')
            if template is None:
                raise ValueError('missing label')
            if kind == 'none':
                return ''
            legal_element = level.find(qn('w:isLgl'))
            legal = legal_element is not None and legal_element.get(qn('w:val'), '1') not in ('0', 'false', 'off')

            chinese_label = kind in _CHINESE_FORMATS
            circle_label = kind in _CIRCLE_LIMITS

            def replace(match):
                nonlocal chinese_label, circle_label
                at = int(match.group(1)) - 1
                element = levels[at][0]
                source_fmt = _value(element, 'numFmt', 'decimal')
                fmt = 'decimal' if legal else source_fmt
                chinese_label = chinese_label or source_fmt in _CHINESE_FORMATS
                circle_label = circle_label or source_fmt in _CIRCLE_LIMITS
                value = counters.get(at, start(at))
                if legal and (source_fmt in _CIRCLE_LIMITS or source_fmt in _CHINESE_FORMATS):
                    _format(value, source_fmt)  # 转为decimal显示前仍检查原始格式的支持范围。
                return _format(value, fmt)

            if kind != 'bullet':
                _format(counters[index], kind)  # 未知格式即使模板没有占位符也不能默默接受。
            result = re.sub(r'%([1-9])', replace, template)
            if chinese_label and not START.match(result):
                raise BadRequestError('中文自动编号模板无法可靠切题；请改用“一、”或“第一题”形式后导入')
            if circle_label and not START.match(result):
                raise BadRequestError('带圈自动编号模板无法可靠切题；请为编号增加句点或顿号后导入')
            suffix = _value(level, 'suff', 'tab')
            if suffix not in ('space', 'tab', 'nothing'):
                raise ValueError('unknown suffix')
            return result + {'space': ' ', 'tab': '\t', 'nothing': ''}[suffix]
        except (ValueError, KeyError, TypeError) as exc:
            raise BadRequestError('Word 自动编号定义不完整；请将编号转为文字后导入') from exc
