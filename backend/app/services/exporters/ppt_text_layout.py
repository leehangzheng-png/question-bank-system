"""Measure the chosen display font; retain conservative padding for Office shaping."""
import re
from pathlib import Path
from PIL import ImageFont
import fitz
from loguru import logger

FONT_CANDIDATES = (
    ('Microsoft YaHei', 'C:/Windows/Fonts/msyh.ttc'),
    ('SimHei', 'C:/Windows/Fonts/simhei.ttf'),
    ('WenQuanYi Micro Hei', '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc'),
    ('Noto Sans SC', '/usr/share/fonts/truetype/noto/NotoSansSC-Regular.ttf'),
    ('PingFang SC', '/System/Library/Fonts/PingFang.ttc'),
)


class TextLayout:
    def __init__(self):
        self.font, self.font_name = None, 'Microsoft YaHei'
        self.glyph_font, self.advances = None, {}
        for name, path in FONT_CANDIDATES:
            if not Path(path).is_file():
                continue
            try:
                font = ImageFont.truetype(path, 72)
                glyph_font = fitz.Font(fontfile=path)
                self.font, self.glyph_font = font, glyph_font
                self.font_name = name
                break
            except (OSError, RuntimeError, ValueError) as exc:
                logger.warning('PPT字体测量候选不可用：{}', type(exc).__name__)
        if self.font is None:
            # 没有度量会退回 3em/字符的保守估算，换行点与真实字体不同；
            # 静默降级会让"本地好好的一上 CI/容器就断词"变成无从查起的悬案。
            logger.warning('PPT 无可用字体度量，改用保守估算换行')

    def width(self, text, size):
        if self.font is None:
            # No local metrics: deliberately allow only three-em characters.
            return len(text) * size * 3
        width = 0
        for character in text:
            if character not in self.advances:
                if len(self.advances) >= 1024:
                    self.advances.clear()
                # Measuring .notdef underestimates the viewer's fallback glyph.
                self.advances[character] = (self.font.getlength(character)
                    if self.glyph_font.has_glyph(ord(character), fallback=0) else 216)
            width += self.advances[character]
        return width * size / 72 * 1.1

    def lines(self, value, size=18, width=790):
        value = re.sub(r'\r\n|[\r\v\f\x85\u2028\u2029]', '\n', value)
        for source in value.split('\n'):
            line = ''
            for character in source.replace('\t', '    '):
                if line and (len(line) >= 256 or self.width(line + character, size) > width):
                    yield line
                    line = ''
                line += character
            yield line

    def fit_metadata(self, value, size=12, width=790):
        value = ' '.join(value.split())
        if self.width(value, size) <= width:
            return value
        # Subject metadata is bounded by its schema; preserve the original in notes.
        while value and self.width(value + '…', size) > width:
            value = value[:-1]
        return value + '…'
