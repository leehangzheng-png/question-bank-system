"""Freeze static textbox typography before moving it into a new document."""
from copy import deepcopy
import re
import unicodedata

from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from lxml import etree

from app.exceptions import BadRequestError

A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'


def require(value):
    if not value:
        raise BadRequestError('Word组合图字体上下文无法可靠保留；请转为PNG图片后导入')


def scripts(text):
    result = set()
    for character in text:
        if character.isspace(): continue
        name = unicodedata.name(character, '')
        if ord(character) < 128: result.add('ascii')
        elif any(word in name for word in ('CJK', 'HIRAGANA', 'KATAKANA', 'HANGUL')): result.add('eastAsia')
        elif unicodedata.bidirectional(character) in ('R', 'AL'): result.add('cs')
        else: result.add('hAnsi')
    return result


def freeze_fonts(clone, part):
    inherited = []
    theme = None
    if part is not None:
        try:
            styles = part.part_related_by(RT.STYLES).element
        except KeyError:
            styles = None
        if styles is not None:
            defaults = styles.find(qn('w:docDefaults')+'/'+qn('w:rPrDefault')+'/'+qn('w:rPr'))
            if defaults is not None: inherited.append(defaults)
            normal = [s for s in styles.findall(qn('w:style'))
                      if s.get(qn('w:type')) == 'paragraph' and s.get(qn('w:default')) in ('1', 'true', 'on')]
            require(len(normal) <= 1)
            chain = []; seen = set()
            current = normal[0] if normal else None
            while current is not None:
                key = current.get(qn('w:styleId'))
                require(key not in seen and len(seen) < 32); seen.add(key)
                props = current.find(qn('w:rPr'))
                if props is not None: chain.append(props)
                parent = current.find(qn('w:basedOn'))
                matches = [s for s in styles.findall(qn('w:style')) if parent is not None
                           and s.get(qn('w:styleId')) == parent.get(qn('w:val'))]
                require(parent is None or len(matches) == 1)
                current = matches[0] if matches else None
            inherited.extend(reversed(chain))

    def resolve(value, key, text):
        nonlocal theme
        match = re.fullmatch(r'(major|minor)(Ascii|HAnsi|EastAsia|Bidi)', value)
        require(match is not None and part is not None)
        if theme is None:
            try: blob = part.part_related_by(RT.THEME).blob
            except KeyError: require(False)
            require(len(blob) <= 2 * 1024**2)
            try:
                theme = etree.fromstring(blob, etree.XMLParser(resolve_entities=False, no_network=True))
            except etree.XMLSyntaxError:
                require(False)
            require(not theme.getroottree().docinfo.doctype)
        family = theme.find(A+'themeElements/'+A+'fontScheme/'+A+match[1]+'Font')
        require(family is not None)
        tag = 'ea' if key == 'eastAsia' else 'cs' if key == 'cs' else 'latin'
        element = family.find(A+tag)
        font = element.get('typeface', '') if element is not None else ''
        # Empty East-Asian/complex-script theme fonts require locale-specific
        # fallback rules. Do not guess a language or silently pick a font.
        require(font)
        return font

    for run in clone.iter(qn('w:r')):
        text = ''.join(t.text or '' for t in run.findall(qn('w:t')))
        if not text.strip(): continue
        direct = run.find(qn('w:rPr'))
        merged = {}; fonts = {}
        for props in [*inherited, direct]:
            if props is None: continue
            require(len(props) <= 64 and len(etree.tostring(props)) <= 256 * 1024)
            seen = set()
            for prop in props:
                require(prop.tag not in seen); seen.add(prop.tag)
                if prop.tag == qn('w:rFonts'):
                    for key in ('ascii', 'hAnsi', 'eastAsia', 'cs'):
                        theme_key = 'cstheme' if key == 'cs' else key+'Theme'
                        literal, themed = prop.get(qn('w:'+key)), prop.get(qn('w:'+theme_key))
                        if literal is not None:
                            fonts[key] = literal; fonts.pop(key+'Theme', None)
                        if themed is not None: fonts[key+'Theme'] = themed
                else: merged[prop.tag] = deepcopy(prop)
        for key in scripts(text):
            if key+'Theme' in fonts: fonts[key] = resolve(fonts[key+'Theme'], key, text)
            require(fonts.get(key))
        properties = OxmlElement('w:rPr'); font_node = OxmlElement('w:rFonts')
        for key, value in fonts.items():
            if key.endswith('Theme'): continue
            require(len(value) <= 256 and not re.search(r'[<>\\/:{}]|url\s*\(', value, re.I))
            font_node.set(qn('w:'+key), value)
        properties.append(font_node)
        for prop in merged.values(): properties.append(prop)
        if direct is not None: run.remove(direct)
        run.insert(0, properties)

    # DrawingML text can have a different inherited font stack. Require
    # explicit static fonts until that stack has an independently verified
    # resolver; never substitute the fresh document's theme silently.
    for run in clone.iter(A+'r'):
        text = ''.join(t.text or '' for t in run.findall(A+'t'))
        if not text.strip(): continue
        props = run.find(A+'rPr'); require(props is not None)
        for key in scripts(text):
            tag = 'ea' if key == 'eastAsia' else 'cs' if key == 'cs' else 'latin'
            font = props.find(A+tag)
            require(font is not None and font.get('typeface') and not font.get('typeface').startswith('+'))
