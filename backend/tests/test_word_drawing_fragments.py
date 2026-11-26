"""Pure vector fragments retain coordinates and reject partial/active content."""
from fractions import Fraction

from docx import Document
from docx.oxml import parse_xml
from lxml import etree
import pytest

from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.image_container_budget import ImageDecodeBudget
from app.services.word_drawing_fragments import collect_fragments, build_fragment_document

NS = '''xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office"
xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
xmlns:wpg="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'''


def vector_xml(label='Q2', width='72pt', height='36pt', extra=''):
    return f'''<w:pict {NS}><v:group style="position:absolute;margin-left:250pt;margin-top:10pt;width:{width};height:{height}" coordorigin="0,0" coordsize="1440,720">
    <v:line from="100,100" to="1300,620" stroked="t" style="position:absolute"><v:stroke color="black" weight="9360" joinstyle="miter" endcap="flat"/></v:line>
    <v:shape type="_x0000_t202" style="position:absolute;left:200;top:200;width:600;height:240" stroked="f"><v:textbox><w:txbxContent><w:p><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/><w:sz w:val="20"/></w:rPr><w:t>{label}</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape>{extra}</v:group></w:pict>'''


def diagram_document(*xmls):
    doc = Document()
    for xml in xmls:
        doc.add_paragraph().add_run()._r.append(parse_xml(xml))
    return doc


def drawingml_line_xml():
    return f'''<w:drawing {NS}><wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="0" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">
    <wp:simplePos x="0" y="0"/><wp:positionH relativeFrom="page"><wp:posOffset>0</wp:posOffset></wp:positionH>
    <wp:positionV relativeFrom="page"><wp:posOffset>0</wp:posOffset></wp:positionV><wp:extent cx="914400" cy="457200"/>
    <wp:wrapNone/><wp:docPr id="1" name="axis"/><wp:cNvGraphicFramePr/>
    <a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"><wpg:wgp>
    <wpg:cNvGrpSpPr/><wpg:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="457200"/>
    <a:chOff x="0" y="0"/><a:chExt cx="914400" cy="457200"/></a:xfrm></wpg:grpSpPr>
    <wps:wsp><wps:cNvSpPr/><wps:spPr><a:xfrm><a:off x="0" y="228600"/><a:ext cx="914400" cy="0"/></a:xfrm>
    <a:prstGeom prst="line"><a:avLst/></a:prstGeom><a:ln w="9525" cap="flat"><a:solidFill><a:srgbClr val="000000"/></a:solidFill><a:miter lim="800000"/></a:ln>
    </wps:spPr><wps:bodyPr/></wps:wsp></wpg:wgp></a:graphicData></a:graphic></wp:anchor></w:drawing>'''


def collect(doc, limit=100):
    return collect_fragments(doc.element.body, max_images=limit, budget=ImageDecodeBudget())


def test_vml_geometry_text_and_source_node_are_preserved(tmp_path):
    doc = diagram_document(vector_xml('2. Diagram text'))
    source = doc.paragraphs[0]._p[0][0]
    original = etree.tostring(source)
    fragments = collect(doc)
    assert len(fragments) == 1
    fragment = fragments[0]
    assert fragment.node is source
    assert (fragment.width_pt, fragment.height_pt) == (Fraction(72), Fraction(36))
    assert b'2. Diagram text' in fragment.xml
    assert b'coordsize="1440,720"' in fragment.xml
    assert b'margin-left:2pt' in fragment.xml
    assert etree.tostring(source) == original
    target = tmp_path / 'figures.docx'
    pages = build_fragment_document(fragments, target)
    assert pages[0]['canvas'] == [76.0, 40.0]
    assert pages[0]['page'] == [96.0, 72.0]
    assert pages[0]['origin'] == [10.0,10.0]
    reopened = Document(target)
    assert '2. Diagram text' in ''.join(reopened.element.body.itertext())


def test_alternate_fallback_is_collected_once_not_both():
    drawing = vector_xml('unselected')
    fallback = vector_xml('selected')
    doc = diagram_document(f'<mc:AlternateContent {NS}><mc:Choice Requires="wps">{drawing}</mc:Choice><mc:Fallback>{fallback}</mc:Fallback></mc:AlternateContent>')
    fragments = collect(doc)
    assert len(fragments) == 1
    assert b'selected' in fragments[0].xml and b'unselected' not in fragments[0].xml


@pytest.mark.parametrize('extra',[
    '<v:shape><v:imagedata r:id="rId9"/></v:shape>',
    '<v:shape><v:imagedata src="https://example.invalid/x.png"/></v:shape>',
    '<w:object><o:OLEObject Type="Embed"/></w:object>',
    '<v:shape><v:textbox><w:txbxContent><w:fldSimple w:instr="INCLUDEPICTURE private"/></w:txbxContent></v:textbox></v:shape>',
    '<v:unknown/>',
    '<v:shape href="file:///private"/>',
    '<v:shape style="background:url(file:///private)"/>',
])
def test_unknown_or_active_or_mixed_content_rejects_entire_group(extra):
    with pytest.raises(BadRequestError, match='组合图'):
        collect(diagram_document(vector_xml(extra=extra)))


@pytest.mark.parametrize('width,height',[('100%','36pt'),('auto','36pt'),('0pt','36pt'),('1e6pt','36pt'),('72pt','-1pt')])
def test_ambiguous_display_size_is_not_guessed(width,height):
    with pytest.raises(BadRequestError, match='尺寸'):
        collect(diagram_document(vector_xml(width=width,height=height)))


def test_image_count_and_total_pixels_are_admitted_before_office(monkeypatch):
    with pytest.raises(PayloadTooLargeError):
        collect(diagram_document(vector_xml(),vector_xml()),limit=1)
    from app.config import settings
    monkeypatch.setattr(settings,'IMAGE_MAX_TOTAL_PIXELS',100)
    with pytest.raises(PayloadTooLargeError,match='像素'):
        collect(diagram_document(vector_xml()))


@pytest.mark.parametrize('kind',['depth','bytes','nodes','page'])
def test_fragment_budgets_reject_before_native_import(kind):
    extra='';width='72pt'
    if kind=='depth':extra='<v:group>'*33+'<v:line from="0,0" to="1,1"/>'+'</v:group>'*33
    elif kind=='bytes':extra='<v:shape alt="'+'a'*270000+'"/>'
    elif kind=='nodes':extra='<v:line from="0,0" to="1,1"/>'*4100
    else:width='1600pt'
    with pytest.raises(PayloadTooLargeError):
        collect(diagram_document(vector_xml(width=width,extra=extra)))


def test_two_different_frames_are_separate_sections(tmp_path):
    fragments=collect(diagram_document(vector_xml('first'),vector_xml('second',width='96pt',height='48pt')))
    pages=build_fragment_document(fragments,tmp_path/'frames.docx')
    assert [row['canvas'] for row in pages]==[[76.0,40.0],[100.0,52.0]]
    assert len(Document(tmp_path/'frames.docx').sections)==2


@pytest.mark.parametrize('uri,accepted',[
    ('http://schemas.microsoft.com/office/word/2010/wordprocessingGroup',True),
    ('https://example.invalid/external',False),
])
def test_drawingml_schema_identifier_is_distinct_from_external_resource(uri,accepted):
    xml=f'''<w:drawing {NS}><wp:anchor><wp:positionH relativeFrom="page"><wp:posOffset>100</wp:posOffset></wp:positionH>
    <wp:positionV relativeFrom="page"><wp:posOffset>100</wp:posOffset></wp:positionV><wp:extent cx="914400" cy="457200"/>
    <a:graphic><a:graphicData uri="{uri}"><wpg:wgp><wpg:cNvGrpSpPr/><wpg:grpSpPr/></wpg:wgp></a:graphicData></a:graphic></wp:anchor></w:drawing>'''
    doc=diagram_document(xml)
    if accepted:
        fragments=collect(doc)
        assert len(fragments)==1 and fragments[0].width_pt==72
    else:
        with pytest.raises(BadRequestError):collect(doc)


@pytest.mark.parametrize('extra',[
    '<v:shape style="width:400;height:400"><v:imagedata/></v:shape>',
    '<v:fill o:relid="rId9"/>',
])
def test_unresolved_picture_layer_cannot_be_ignored(extra):
    with pytest.raises(BadRequestError):collect(diagram_document(vector_xml(extra=extra)))


def test_root_flip_and_rotation_are_retained():
    xml=vector_xml().replace('position:absolute;margin-left:250pt','rotation:180;flip:x;position:absolute;margin-left:250pt',1)
    fragment=collect(diagram_document(xml))[0]
    assert b'rotation:180' in fragment.xml and b'flip:x' in fragment.xml


def test_proof_raster_is_also_admitted_before_native_allocation(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings,'IMAGE_MAX_FRAME_PIXELS',15000)
    with pytest.raises(PayloadTooLargeError):collect(diagram_document(vector_xml()))
