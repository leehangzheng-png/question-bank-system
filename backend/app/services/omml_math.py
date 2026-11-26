"""OMML原生公式转KaTeX；不认识的结构拒绝导入，避免静默丢公式。"""
from app.exceptions import BadRequestError

M = '{http://schemas.openxmlformats.org/officeDocument/2006/math}'
SYMBOLS = {'−': '-', '﹣': '-', '×': r'\times ', '÷': r'\div ', '≤': r'\leq ',
           '≥': r'\geq ', '≠': r'\neq ', 'π': r'\pi ', '∞': r'\infty ',
           '∠': r'\angle ', '△': r'\triangle ', '⊥': r'\perp ', '±': r'\pm '}


def _text(value):
    return ''.join(SYMBOLS.get(c, '\\' + c if c in '{}%#$&_\\' else c) for c in value)


def omml_to_latex(element) -> str:
    tag = element.tag.split('}')[-1]
    def argument(name):
        child = element.find(M + name)
        return omml_to_latex(child) if child is not None else ''
    def property_value(group, name, default):
        child = element.find(f'{M}{group}/{M}{name}')
        return child.get(M + 'val', default) if child is not None else default
    def children():
        return ''.join(omml_to_latex(child) for child in element)

    if tag == 't':
        return _text(element.text or '')
    if tag.endswith('Pr') or tag in ('ctrlPr', 'oMathParaPr'):
        return ''
    if tag in ('oMath', 'oMathPara', 'r', 'e', 'num', 'den', 'sub', 'sup', 'deg', 'fName', 'lim'):
        return children()
    if tag == 'f':
        return r'\frac{' + argument('num') + '}{' + argument('den') + '}'
    if tag in ('sSup', 'sSub', 'sSubSup'):
        result = '{' + argument('e') + '}'
        if tag in ('sSub', 'sSubSup'):
            result += '_{' + argument('sub') + '}'
        if tag in ('sSup', 'sSubSup'):
            result += '^{' + argument('sup') + '}'
        return result
    if tag == 'rad':
        degree = argument('deg')
        return r'\sqrt' + ('[' + degree + ']' if degree else '') + '{' + argument('e') + '}'
    if tag == 'd':
        left = property_value('dPr', 'begChr', '(')
        right = property_value('dPr', 'endChr', ')')
        def delimiter(char):
            # Empty/space delimiters in Word mean an invisible side. An
            # empty string also satisfies `char in '{}'`, producing a bare
            # backslash unless it is handled before escaping braces.
            if not char.strip():
                return '.'
            return '\\' + char if char in ('{', '}') else char
        parts = [omml_to_latex(child) for child in element if child.tag == M + 'e']
        separator = property_value('dPr', 'sepChr', '|')
        separator = r'\middle|' if separator == '|' else _text(separator)
        return r'\left' + delimiter(left) + separator.join(parts) + r'\right' + delimiter(right)
    if tag == 'func':
        return argument('fName') + ' ' + argument('e')
    if tag == 'groupChr':
        if (len(element.findall(M + 'e')) != 1
                or len(element.findall(M + 'groupChrPr')) > 1
                or any(child.tag not in (M + 'e', M + 'groupChrPr') for child in element)):
            raise BadRequestError('Word公式分组结构不完整或包含未知内容')
        properties = element.find(M + 'groupChrPr')
        if properties is not None:
            allowed = (M + 'chr', M + 'pos', M + 'vertJc', M + 'ctrlPr')
            if (any(child.tag not in allowed for child in properties)
                    or any(len(properties.findall(name)) > 1 for name in allowed)):
                raise BadRequestError('Word公式分组属性重复或包含未知内容')
        def group_property(name, absent, present):
            node = element.find(f'{M}groupChrPr/{M}{name}')
            if node is not None and (len(node) or (node.text or '').strip()):
                raise BadRequestError('Word公式分组属性包含未知内容')
            return node.get(M + 'val', present) if node is not None else absent
        # OMML 中“省略元素”和“存在但省略 val”的默认值并不总是相同。
        char = group_property('chr', '⏟', '')
        position = group_property('pos', 'bot', 'bot')
        baseline = group_property('vertJc', 'top', 'bot')
        if (position, baseline) not in (('bot', 'top'), ('top', 'bot')):
            raise BadRequestError('Word公式暂不支持的分组基线布局')
        body = argument('e')
        if char == '':
            return '{' + body + '}'
        if (char, position) == ('⏜', 'top'):
            # 弧记号（如 ⌢AB）在 Word 里既可写成 accent 也可写成 top-half
            # bracket 的分组字符；KaTeX 没有 \overgroup，用 \overset{\frown}{}。
            return r'\overset{\frown}{' + body + '}'
        command = {
            ('⏟', 'bot'): 'underbrace', ('⏞', 'top'): 'overbrace',
            ('←', 'top'): 'overleftarrow', ('←', 'bot'): 'underleftarrow',
            ('→', 'top'): 'overrightarrow', ('→', 'bot'): 'underrightarrow',
            ('↔', 'top'): 'overleftrightarrow', ('↔', 'bot'): 'underleftrightarrow',
        }.get((char, position))
        if command is None:
            raise BadRequestError('Word公式暂不支持的分组字符或方向: ' + char)
        return '\\' + command + '{' + body + '}'
    if tag in ('limLow', 'limUpp'):
        base = element.find(M + 'e')
        if base is not None and base.find('.//' + M + 'groupChr') is not None:
            command = 'underset' if tag == 'limLow' else 'overset'
            return '\\' + command + '{' + argument('lim') + '}{' + argument('e') + '}'
        return '{' + argument('e') + '}' + ('_' if tag == 'limLow' else '^') + '{' + argument('lim') + '}'
    if tag == 'nary':
        char = property_value('naryPr', 'chr', '∫')
        operator = {'∫': r'\int', '∑': r'\sum', '∏': r'\prod', '∮': r'\oint'}.get(char)
        if operator is None:
            raise BadRequestError('Word公式暂不支持的运算符: ' + char)
        return operator + '_{' + argument('sub') + '}^{' + argument('sup') + '} ' + argument('e')
    if tag == 'bar':
        command = 'underline' if property_value('barPr', 'pos', 'top') == 'bot' else 'overline'
        return '\\' + command + '{' + argument('e') + '}'
    if tag == 'acc':
        char = property_value('accPr', 'chr', '^')
        if char in ('⌢', '⏜'):
            return r'\overset{\frown}{' + argument('e') + '}'
        command = {'^': 'hat', 'ˆ': 'hat', '̅': 'overline', '→': 'vec', '⃗': 'vec', '˙': 'dot', '̇': 'dot'}.get(char)
        if command is None:
            raise BadRequestError('Word公式暂不支持的重音符号: ' + char)
        return '\\' + command + '{' + argument('e') + '}'
    if tag == 'sPre':
        # 前置上下标（如同位素 ${}_{2}^{3}\mathit{He}）：基数在前，脚本必须
        # 挂在空基上，否则 KaTeX 会把它们解释成前一项的后标。
        sub, sup = argument('sub'), argument('sup')
        return '{}' + ('_{' + sub + '}' if sub else '') + ('^{' + sup + '}' if sup else '') + argument('e')
    if tag == 'borderBox':
        return r'\boxed{' + argument('e') + '}'
    if tag == 'eqArr':
        return r'\begin{aligned}' + r'\\'.join(omml_to_latex(child) for child in element if child.tag == M + 'e') + r'\end{aligned}'
    if tag == 'm':
        rows = [' & '.join(omml_to_latex(cell) for cell in row if cell.tag == M + 'e')
                for row in element if row.tag == M + 'mr']
        return r'\begin{matrix}' + r'\\'.join(rows) + r'\end{matrix}'
    raise BadRequestError('Word公式包含暂不支持的结构: ' + tag)
