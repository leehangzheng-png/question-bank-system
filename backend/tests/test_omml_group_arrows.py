"""Horizontal grouping arrows retain direction, placement and centered labels."""
import pytest
from docx import Document
from docx.oxml import parse_xml

from app.exceptions import BadRequestError
from app.services.omml_math import omml_to_latex
from app.services.smart_doc_parser import SmartDocParser
from tests.test_document_recognition import MATH
from tests.test_omml_group_characters import group

ARROWS = [('←', 'leftarrow'), ('→', 'rightarrow'), ('↔', 'leftrightarrow')]


@pytest.mark.parametrize('char,suffix', ARROWS)
@pytest.mark.parametrize('position,baseline,prefix', [('top','bot','over'), ('bot','top','under')])
def test_docx_arrow_group_preserves_nested_fraction(tmp_path, char, suffix, position, baseline, prefix):
    properties = f'<m:chr m:val="{char}"/><m:pos m:val="{position}"/><m:vertJc m:val="{baseline}"/>'
    body = '<m:f><m:num><m:r><m:t>a</m:t></m:r></m:num><m:den><m:r><m:t>b</m:t></m:r></m:den></m:f>'
    doc = Document()
    paragraph = doc.add_paragraph('1. 计算')
    paragraph._p.append(parse_xml(f'<m:oMath {MATH}>{group(properties, body)}</m:oMath>'))
    paragraph.add_run('的值')
    path = tmp_path / 'arrow.docx'
    doc.save(path)
    extracted = SmartDocParser()._parse_docx(path)
    assert extracted[0] == '1. 计算$\\' + prefix + suffix + r'{\frac{a}{b}}$的值'
    assert extracted.metadata['formula_count'] == 1
    assert extracted[1] == []


@pytest.mark.parametrize('char,suffix', ARROWS)
@pytest.mark.parametrize('position,baseline,limit,label,prefix', [
    ('top','bot','limUpp','overset','over'), ('bot','top','limLow','underset','under')])
def test_arrow_annotation_stays_centered(char, suffix, position, baseline, limit, label, prefix):
    properties = f'<m:chr m:val="{char}"/><m:pos m:val="{position}"/><m:vertJc m:val="{baseline}"/>'
    xml = f'<m:oMath {MATH}><m:{limit}><m:e>{group(properties)}</m:e><m:lim><m:r><m:t>n</m:t></m:r></m:lim></m:{limit}></m:oMath>'
    assert omml_to_latex(parse_xml(xml)) == '\\' + label + '{n}{\\' + prefix + suffix + '{x+y}}'


@pytest.mark.parametrize('char,suffix', ARROWS)
def test_arrow_omitted_position_retains_default_bottom(char, suffix):
    xml = f'<m:oMath {MATH}>{group(f"<m:chr m:val=\"{char}\"/>")}</m:oMath>'
    assert omml_to_latex(parse_xml(xml)) == '\\under' + suffix + '{x+y}'


@pytest.mark.parametrize('char,suffix', ARROWS)
@pytest.mark.parametrize('position', ['top', 'bot'])
def test_arrow_unsupported_baseline_still_rejects(char, suffix, position):
    properties = f'<m:chr m:val="{char}"/><m:pos m:val="{position}"/><m:vertJc m:val="{position}"/>'
    with pytest.raises(BadRequestError, match='基线'):
        omml_to_latex(parse_xml(f'<m:oMath {MATH}>{group(properties)}</m:oMath>'))
