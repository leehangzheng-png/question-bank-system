"""Measured inline formula rows; formulas stay atomic when wrapping slides."""
import re
from .math_segments import render_segments


def math_rows(value,layout,renderer,width=790):
    row=[]; used=0.; text=''

    def append_text():
        nonlocal text
        if text:
            # LibreOffice adds CJK/Latin shaping space beyond raw glyph
            # advances. Reserve it in both the textbox and the row budget.
            row.append(('text',text,layout.width(text,18)*1.12+4,26.))
            text=''

    for kind,source in render_segments(value):
        if kind=='text':
            source=re.sub(r'\r\n|[\r\v\f\x85\u2028\u2029]','\n',source).replace('\t','    ')
            for character in source:
                if character=='\n':
                    append_text()
                    yield row
                    row=[];used=0.
                    continue
                advance=layout.width(character,18)*1.12+(4 if not text else 0)
                if row or text:
                    if used+advance>width or len(text)>=256:
                        append_text()
                        yield row
                        row=[];used=0.
                        advance=layout.width(character,18)*1.12+4
                text+=character;used+=advance
        else:
            append_text()
            formula=renderer.render(source,size=18,display=kind=='display',max_width=width)
            if row and (kind=='display' or used+formula.width>width):
                yield row
                row=[];used=0.
            row.append(('formula',formula,formula.width,formula.height+4))
            used+=formula.width
            if kind=='display':
                yield row
                row=[];used=0.
    append_text()
    if row: yield row
