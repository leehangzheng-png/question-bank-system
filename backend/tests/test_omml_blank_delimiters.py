"""Word can represent an invisible delimiter as a literal space."""
from xml.etree import ElementTree as ET
import pytest
from app.services.omml_math import omml_to_latex, M


@pytest.mark.parametrize('blank', [' ', '\u00a0', ''])
@pytest.mark.parametrize('side', ['begChr', 'endChr'])
def test_blank_word_delimiter_is_valid_invisible_latex(blank, side):
    element = ET.Element(M + 'd')
    properties = ET.SubElement(element, M + 'dPr')
    ET.SubElement(properties, M + side, {M + 'val': blank})
    body = ET.SubElement(element, M + 'e')
    ET.SubElement(body, M + 't').text = 'x=2'
    expected = r'\left.x=2\right)' if side == 'begChr' else r'\left(x=2\right.'
    assert omml_to_latex(element) == expected


def test_visible_delimiters_and_default_delimiters_keep_their_meaning():
    element = ET.fromstring(f'<m:d xmlns:m="{M[1:-1]}"><m:dPr><m:begChr m:val="{{"/><m:endChr m:val="}}"/></m:dPr><m:e><m:r><m:t>x</m:t></m:r></m:e></m:d>')
    assert omml_to_latex(element) == r'\left\{x\right\}'
    element.remove(element.find(M + 'dPr'))
    assert omml_to_latex(element) == r'\left(x\right)'
