"""Bounded, non-executing MTEF 3/5 reader for legacy inline equations.

Read records in order; never scan ahead for a plausible equation after damage.
Unsupported structures fall back to the source preview in the Word parser.
Reference: MathType MTEF v3/v5 record specification (Design Science).
"""
from dataclasses import dataclass
import unicodedata

from app.services.omml_math import _text

MAX_BYTES = 65536
MAX_RECORDS = 4096
MAX_DEPTH = 32
MAX_OUTPUT = 16384


class UnsupportedEquation(ValueError):
    """No complete, faithful conversion is available for this equation."""


def require(condition):
    if not condition:
        raise UnsupportedEquation('Unsupported or malformed MTEF equation')


@dataclass(frozen=True)
class Node:
    kind: str
    text: str


class Reader:
    def __init__(self, data):
        require(5 <= len(data) <= MAX_BYTES)
        self.data, self.pos, self.records = data, 0, 0
        self.version = self.byte()
        require(self.version in (3, 5))
        self.take(4)  # platform, product and product version
        if self.version == 5:
            self.string()
            require(self.byte() in (0, 1))  # inline/display preference

    def take(self, size):
        require(0 <= size <= len(self.data)-self.pos)
        value = self.data[self.pos:self.pos+size]
        self.pos += size
        return value

    def byte(self):
        return self.take(1)[0]

    def word(self):
        return int.from_bytes(self.take(2), 'little')

    def uint(self):
        value = self.byte()
        return self.word() if value == 255 else value

    def string(self):
        start = self.pos
        while self.byte():
            require(self.pos-start <= 256)
        return self.data[start:self.pos-1]

    def nudge(self):
        if self.take(2) == b'\x80\x80':
            self.take(4)

    def ruler(self):
        count = self.byte()
        require(count <= 64)
        self.take(count*3)

    def dimensions(self):
        count = self.byte()
        require(count <= 64)
        pending = None
        def nibble():
            nonlocal pending
            if pending is not None:
                value, pending = pending, None
                return value
            value = self.byte()
            pending = value & 15
            return value >> 4
        for _ in range(count):
            require(nibble() <= 4)  # dimension units
            for _ in range(24):
                digit = nibble()
                if digit == 15:
                    break
                require(digit <= 11)
            else:
                raise UnsupportedEquation('Unterminated MTEF dimension')

    def preferences(self):
        require(self.byte() == 0)
        self.dimensions()
        self.dimensions()
        count = self.byte()
        require(count <= 64)
        for _ in range(count):
            if self.uint():
                self.byte()

    def sequence(self, depth=0):
        require(depth <= MAX_DEPTH)
        nodes = []
        while True:
            self.records += 1
            require(self.records <= MAX_RECORDS)
            tag = self.byte()
            kind, opts = (tag & 15, tag >> 4) if self.version == 3 else (tag, 0)
            if kind == 0:
                require(opts == 0)
                return nodes
            if self.version == 5 and kind in (1, 2, 3, 4, 5, 6):
                opts = self.byte()
            if opts & 8:
                self.nudge()
            if kind == 1:
                require(opts & ~15 == 0)
                if opts & 4: self.take(2)
                if opts & 2:
                    require(self.byte() == 7)
                    self.ruler()
                items = [] if opts & 1 else self.sequence(depth+1)
                nodes.append(Node('line', self.join(items)))
            elif kind == 2:
                require(opts & ~(11 if self.version == 3 else 63) == 0)
                typeface = self.byte()
                require(not opts & 32)  # no MTCode: cannot infer from arbitrary font glyph
                code = self.word()
                if self.version == 3:
                    # v3 Symbol/custom-font positions are font dependent, unlike v5 MTCode.
                    require(typeface in (129,130,131,134,135,136))
                    if typeface == 134 and code < 256:
                        require(chr(code) in '+-=()[]<>|/.,;:!%°')
                if self.version == 5:
                    require(not (opts & 4 and opts & 16))
                    require(not opts & 2 or typeface == 130)
                    if opts & 4: self.byte()
                    if opts & 16: self.word()
                spaces = {0xEF04: r'\;'}  # MT thick space, not an unknown private glyph
                require(code in spaces or (code > 0 and unicodedata.category(chr(code)) not in ('Cc','Cs','Co','Cn')))
                value = spaces.get(code, _text(chr(code)))
                if typeface == 135:
                    value = r'\mathbf{' + value + '}'
                if opts & (2 if self.version == 3 else 1):
                    decorations = self.sequence(depth+1)
                    for decoration in decorations:
                        require(decoration.kind == 'embell')
                        value = decoration.text.format(value)
                kind = 'char'
                # A style may be applied to punctuation/numerals as well as names.
                # Parentheses remain delimiters even when the author used function font.
                if typeface == 130 and (chr(code).isalpha() or (chr(code).isdigit() and nodes
                        and nodes[-1].kind in ('function', 'function_start'))):
                    kind = 'function_start' if self.version == 5 and opts & 2 else 'function'
                nodes.append(Node(kind, value))
            elif kind == 3:
                require(opts & ~8 == 0)
                selector, variation = self.byte(), self.byte()
                if self.version == 5 and variation & 128:
                    variation = (variation & 127) | self.byte() << 8
                require(self.byte() == 0)
                items = self.sequence(depth+1)
                nodes.append(Node('math', self.template(selector, variation, items)))
            elif kind == 6:
                require(opts & ~8 == 0)
                code = self.byte()
                patterns = {2:r'\dot{{{}}}',3:r'\ddot{{{}}}',5:"{}'",6:"{}''",
                            8:r'\tilde{{{}}}',9:r'\hat{{{}}}',11:r'\vec{{{}}}',17:r'\overline{{{}}}'}
                require(code in patterns)
                nodes.append(Node('embell', patterns[code]))
            elif kind == 7:
                require(opts == 0)
                self.ruler()
            elif kind == 8:
                require(opts == 0)
                if self.version == 3:
                    raise UnsupportedEquation('Custom MTEF3 font encoding requires source preview')
                else:
                    self.uint(); self.byte()
            elif kind == 9:
                require(opts == 0)
                selection = self.byte()
                self.take(2 if selection == 101 else 3 if selection == 100 else 1)
            elif 10 <= kind <= 14:
                require(opts == 0)
            elif self.version == 5 and kind == 17:
                self.uint(); self.string()
            elif self.version == 5 and kind == 18:
                self.preferences()
            elif self.version == 5 and kind == 19:
                self.string()
            else:
                raise UnsupportedEquation('Unsupported MTEF record')
            require(sum(len(n.text) for n in nodes) <= MAX_OUTPUT)

    @staticmethod
    def join(nodes):
        require(all(n.kind != 'embell' for n in nodes))
        output = []
        function = []
        for node in nodes:
            if node.kind in ('function', 'function_start'):
                if node.kind == 'function_start' and function:
                    output.append(r'\operatorname{' + ''.join(function) + '}')
                    function = []
                function.append(node.text)
            else:
                if function:
                    output.append(r'\operatorname{' + ''.join(function) + '}')
                    function = []
                output.append(node.text)
        if function:
            output.append(r'\operatorname{' + ''.join(function) + '}')
        result = ''.join(output)
        require(len(result) <= MAX_OUTPUT)
        return result

    def template(self, selector, variation, nodes):
        if self.version == 3:
            selector = {13:10,14:11,16:12,17:13}.get(selector, selector if selector <= 7 else -1)
        lines = [n.text for n in nodes if n.kind == 'line']
        other = [n for n in nodes if n.kind != 'line']
        if selector == 11:
            require(len(lines) == 2 and all(lines) and not other and variation in (0,1))
            return r'\frac{' + lines[0] + '}{' + lines[1] + '}'
        if selector in (0,1,2,3,4,5,6,7):
            require(len(lines) == 1 and bool(lines[0]))
            left,right = {0:(r'\langle',r'\rangle'),1:('(',')'),2:(r'\{',r'\}'),
                          3:('[',']'),4:('|','|'),5:(r'\Vert',r'\Vert'),
                          6:(r'\lfloor',r'\rfloor'),7:(r'\lceil',r'\rceil')}[selector]
            require(variation in ((0,1,2) if self.version == 3 else (1,2,3)))
            # MTEF5 may include the actual fence glyphs as extra CHAR records.
            require(not other or (len(other) == 2 and all(n.kind == 'char' for n in other)
                                   and [n.text for n in other] == [left,right]))
            show_left = variation != 2 if self.version == 3 else bool(variation & 1)
            show_right = variation != 1 if self.version == 3 else bool(variation & 2)
            return r'\left'+(left if show_left else '.')+lines[0]+r'\right'+(right if show_right else '.')
        if selector == 10:
            require(variation in (0,1) and len(lines) == 2 and lines[0] and not other)
            require(bool(lines[1]) == bool(variation))
            return r'\sqrt'+('['+lines[1]+']' if variation else '')+'{'+lines[0]+'}'
        if selector in (12,13):
            require(variation == 0 and len(lines) == 1 and lines[0] and not other)
            return ('\\underline{' if selector == 12 else '\\overline{')+lines[0]+'}'
        raise UnsupportedEquation('Unsupported MTEF template')


def mtef_to_latex(data: bytes) -> str:
    reader = Reader(data)
    result = reader.join(reader.sequence())
    require(reader.pos == len(data) and bool(result.strip()) and len(result) <= MAX_OUTPUT)
    return result
