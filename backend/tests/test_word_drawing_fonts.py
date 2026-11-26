from docx import Document
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from lxml import etree
import pytest
from app.exceptions import BadRequestError
from app.services.image_container_budget import ImageDecodeBudget
from app.services.word_drawing_fragments import collect_fragments
from tests.test_word_drawing_fragments import diagram_document, vector_xml


def fragment(doc):
    return etree.fromstring(collect_fragments(doc.element.body, max_images=10,
        budget=ImageDecodeBudget(), part=doc.part)[0].xml)


def test_textbox_inherits_source_normal_font_and_size_without_changing_source():
    doc = diagram_document(vector_xml('abc'))
    doc.styles['Normal'].font.name = 'Arial'
    from docx.shared import Pt
    doc.styles['Normal'].font.size = Pt(16)
    properties = next(doc.element.body.iter(qn('w:rPr')))
    for child in list(properties): properties.remove(child)
    original = etree.tostring(doc.element.body)
    root = fragment(doc)
    fonts = next(root.iter(qn('w:rFonts')))
    assert fonts.get(qn('w:ascii')) == 'Arial'
    assert next(root.iter(qn('w:sz'))).get(qn('w:val')) == '32'
    assert etree.tostring(doc.element.body) == original


def test_theme_font_is_resolved_from_source_and_no_theme_dependency_remains():
    doc = diagram_document(vector_xml('abc'))
    fonts = next(doc.element.body.iter(qn('w:rFonts')))
    fonts.attrib.clear(); fonts.set(qn('w:asciiTheme'), 'majorAscii')
    root = fragment(doc)
    result = next(root.iter(qn('w:rFonts')))
    assert result.get(qn('w:ascii')) == 'Calibri'
    assert not any(key.endswith('Theme') for key in result.attrib)


def test_unknown_theme_font_cannot_be_silently_substituted():
    doc = diagram_document(vector_xml('abc'))
    fonts = next(doc.element.body.iter(qn('w:rFonts')))
    fonts.set(qn('w:asciiTheme'), 'unknownFamily')
    with pytest.raises(BadRequestError, match='字体'):
        fragment(doc)


@pytest.mark.parametrize('font', ['Arial', ''])
def test_complex_script_theme_uses_the_actual_lowercase_ooxml_attribute(font):
    doc = diagram_document(vector_xml('مرحبا'))
    normal = doc.styles['Normal'].element.get_or_add_rPr()
    from docx.oxml import OxmlElement
    inherited = OxmlElement('w:rFonts'); inherited.set(qn('w:cs'), 'Times New Roman')
    normal.append(inherited)
    direct = next(doc.element.body.iter(qn('w:rFonts')))
    direct.set(qn('w:cstheme'), 'majorBidi')
    theme_part = doc.part.part_related_by(RT.THEME)
    theme = etree.fromstring(theme_part.blob)
    ns = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
    theme.find(ns+'themeElements/'+ns+'fontScheme/'+ns+'majorFont/'+ns+'cs').set('typeface', font)
    theme_part._blob = etree.tostring(theme)
    if not font:
        with pytest.raises(BadRequestError, match='字体'): fragment(doc)
    else:
        result = next(fragment(doc).iter(qn('w:rFonts')))
        assert result.get(qn('w:cs')) == font
        assert result.get(qn('w:cstheme')) is None
