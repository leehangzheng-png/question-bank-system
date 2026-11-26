"""旧式公式只读取可显示预览，缺失/不支持的来源不能静默消失。"""
import io

import pytest
from PIL import Image
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part

from app.config import settings
from app.exceptions import BadRequestError
from app.services.document_fidelity import prepare_document_preview
from app.services.smart_doc_parser import SmartDocParser


NS = (nsdecls('w', 'r', 'a', 'm') +
      ' xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office"'
      ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
      ' xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"')


def _image(doc, data=None, suffix='png', content_type='image/png'):
    if data is None:
        output = io.BytesIO()
        Image.new('RGB', (40, 20), 'blue').save(output, format='PNG')
        data = output.getvalue()
    part = Part(PackURI('/word/media/legacy.' + suffix), content_type, data, doc.part.package)
    return doc.part.relate_to(part, RT.IMAGE), data


def _pict(rid):
    return f'<w:pict><v:shape id="formula"><v:imagedata r:id="{rid}"/></v:shape></w:pict>'


def _object(rid=None):
    preview = f'<v:shape id="formula"><v:imagedata r:id="{rid}"/></v:shape>' if rid else ''
    return (f'<w:object>{preview}<o:OLEObject Type="Embed" ProgID="Equation.3"'
            ' ShapeID="formula"/></w:object>')


def _save(doc, tmp_path):
    path = tmp_path / 'legacy.docx'
    doc.save(path)
    return path


@pytest.mark.parametrize('kind', ['pict', 'object'])
def test_legacy_preview_stays_at_its_inline_position(tmp_path, kind):
    doc = Document()
    rid, expected = _image(doc)
    paragraph = doc.add_paragraph('1. 计算')
    run = paragraph.add_run()
    run._r.append(parse_xml(f'<w:t {NS}>左</w:t>'))
    run._r.append(parse_xml(f'<root {NS}>{_pict(rid) if kind == "pict" else _object(rid)}</root>')[0])
    run.add_text('右的值。')
    extracted = SmartDocParser()._parse_docx(_save(doc, tmp_path))
    text, images = extracted
    assert text == '1. 计算左{{img:0}}右的值。'
    assert images == [expected]
    assert extracted.metadata['legacy_image_indices'] == [0]
    assert extracted.metadata['warnings']


def test_legacy_formula_in_table_and_explanation_keeps_document_order(tmp_path):
    doc = Document()
    rid, expected = _image(doc)
    doc.add_paragraph('1. 已知式子')
    cell = doc.add_table(rows=1, cols=1).cell(0, 0)
    cell.paragraphs[0].add_run()._r.append(parse_xml(f'<root {NS}>{_object(rid)}</root>')[0])
    paragraph = doc.add_paragraph('答案：已知\n解析：由')
    paragraph.add_run()._r.append(parse_xml(f'<root {NS}>{_object(rid)}</root>')[0])
    paragraph.add_run('可知。')
    text, images = SmartDocParser()._parse_docx(_save(doc, tmp_path))
    assert text == '1. 已知式子\n{{img:0}}\n答案：已知\n解析：由{{img:1}}可知。'
    assert images == [expected, expected]


@pytest.mark.parametrize('placement', ['run', 'paragraph'])
def test_alternate_content_uses_one_supported_fallback(tmp_path, placement):
    doc = Document()
    rid, expected = _image(doc)
    paragraph = doc.add_paragraph('1. 识别式子')
    alternate = parse_xml(f'<mc:AlternateContent {NS}>'
        f'<mc:Choice Requires="w14"><w:drawing><a:blip r:embed="{rid}"/></w:drawing></mc:Choice>'
        f'<mc:Fallback>{_pict(rid)}</mc:Fallback></mc:AlternateContent>')
    (paragraph.add_run()._r if placement == 'run' else paragraph._p).append(alternate)
    text, images = SmartDocParser()._parse_docx(_save(doc, tmp_path))
    assert text == '1. 识别式子{{img:0}}'
    assert images == [expected]


def test_alternate_native_math_preferred_without_duplicate_preview(tmp_path):
    doc = Document()
    rid, _ = _image(doc)
    paragraph = doc.add_paragraph('1. 求')
    paragraph._p.append(parse_xml(f'<mc:AlternateContent {NS}>'
        '<mc:Choice Requires="m"><m:oMath><m:r><m:t>x</m:t></m:r></m:oMath></mc:Choice>'
        f'<mc:Fallback>{_pict(rid)}</mc:Fallback></mc:AlternateContent>'))
    extracted = SmartDocParser()._parse_docx(_save(doc, tmp_path))
    assert extracted[0] == '1. 求$x$'
    assert extracted[1] == []
    assert extracted.metadata['formula_count'] == 1


@pytest.mark.parametrize('kind', ['no_preview', 'missing_relation', 'external_relation', 'metafile'])
def test_unreadable_legacy_formula_rejected_before_session_creation(tmp_path, monkeypatch, kind):
    doc = Document()
    rid = None
    if kind == 'missing_relation':
        rid = 'rId999'
    elif kind == 'external_relation':
        rid = doc.part.relate_to('https://example.invalid/formula.png', RT.IMAGE, is_external=True)
    elif kind == 'metafile':
        rid, _ = _image(doc, b'\xd7\xcd\xc6\x9a' + b'\x00' * 40, 'wmf', 'image/x-wmf')
    paragraph = doc.add_paragraph('1. 求式子的值')
    paragraph.add_run()._r.append(parse_xml(f'<root {NS}>{_object(rid)}</root>')[0])
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    with pytest.raises(BadRequestError, match='预览|图片|WMF'):
        SmartDocParser().parse(_save(doc, tmp_path))
    assert not (tmp_path / 'uploads' / 'smart_doc').exists()


def test_legacy_preview_count_uses_same_image_limit(tmp_path):
    doc = Document()
    rid, _ = _image(doc)
    paragraph = doc.add_paragraph('1. 公式')
    for _ in range(2):
        paragraph.add_run()._r.append(parse_xml(f'<root {NS}>{_object(rid)}</root>')[0])
    with pytest.raises(BadRequestError, match='图片.*上限'):
        SmartDocParser(max_images=1)._parse_docx(_save(doc, tmp_path))


def test_legacy_image_source_cannot_be_dropped_from_preview(tmp_path, monkeypatch):
    doc = Document()
    rid, _ = _image(doc)
    paragraph = doc.add_paragraph('1. 求式子的值')
    paragraph.add_run()._r.append(parse_xml(f'<root {NS}>{_object(rid)}</root>')[0])
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    extracted = SmartDocParser().parse(_save(doc, tmp_path))
    result = prepare_document_preview(extracted, {'mode': 'ai', 'questions': [
        {'content': '求式子的值', 'answer': '', 'options': [], 'explanation': '', 'uncertain': False}
    ], 'total_count': 1})
    assert result['mode'] == 'heuristic'
    assert '{{img:0}}' in result['questions'][0]['content_full']
    assert result['questions'][0]['uncertain'] is True


def test_faithful_ai_still_marks_legacy_formula_for_review(tmp_path, monkeypatch):
    doc = Document()
    rid, _ = _image(doc)
    paragraph = doc.add_paragraph('1. 求式子的值')
    paragraph.add_run()._r.append(parse_xml(f'<root {NS}>{_object(rid)}</root>')[0])
    doc.add_paragraph('2. 普通文字题')
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    extracted = SmartDocParser().parse(_save(doc, tmp_path))
    result = prepare_document_preview(extracted, {'mode': 'ai', 'questions': [
        {'content_full': '求式子的值{{img:0}}', 'answer': '', 'options': [], 'explanation': '', 'uncertain': False},
        {'content_full': '普通文字题', 'answer': '', 'options': [], 'explanation': '', 'uncertain': False},
    ], 'total_count': 2})
    assert result['mode'] == 'ai'
    assert [q['uncertain'] for q in result['questions']] == [True, False]


@pytest.mark.parametrize('fallback', [
    '', '<w:unknown>不能丢失的公式内容</w:unknown>',
    '<w:r><w:t/></w:r>', '<w:r><w:t xml:space="preserve">   </w:t></w:r>',
    '<w:r><w:br/></w:r>', '<w:unknown>公式</w:unknown><w:r><w:t/></w:r>',
])
def test_empty_or_unsupported_compatibility_fallback_cannot_silently_disappear(tmp_path, fallback):
    doc = Document()
    paragraph = doc.add_paragraph('1. 求')
    paragraph.add_run()._r.append(parse_xml(f'<mc:AlternateContent {NS}>'
        '<mc:Choice Requires="w14"><w:unknown/></mc:Choice>'
        f'<mc:Fallback>{fallback}</mc:Fallback></mc:AlternateContent>'))
    with pytest.raises(BadRequestError, match='兼容.*预览'):
        SmartDocParser()._parse_docx(_save(doc, tmp_path))


def test_missing_modern_picture_relation_cannot_silently_disappear(tmp_path):
    doc = Document()
    paragraph = doc.add_paragraph('1. 图形题')
    paragraph.add_run()._r.append(parse_xml(f'<w:drawing {NS}><a:blip r:embed="rId999"/></w:drawing>'))
    with pytest.raises(BadRequestError, match='图片.*关系'):
        SmartDocParser()._parse_docx(_save(doc, tmp_path))


def test_formula_count_only_includes_selected_compatibility_branch(tmp_path):
    doc = Document()
    paragraph = doc.add_paragraph('1. 求')
    paragraph._p.append(parse_xml(f'<mc:AlternateContent {NS}>'
        '<mc:Choice Requires="m"><m:oMath><m:r><m:t>x</m:t></m:r></m:oMath></mc:Choice>'
        '<mc:Fallback><m:oMath><m:r><m:t>y</m:t></m:r></m:oMath></mc:Fallback></mc:AlternateContent>'))
    extracted = SmartDocParser()._parse_docx(_save(doc, tmp_path))
    assert extracted[0] == '1. 求$x$'
    assert extracted.metadata['formula_count'] == 1
