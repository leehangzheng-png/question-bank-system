"""Standard WMF uses the physical size of its exact Word picture occurrence."""
from io import BytesIO
import struct
import sys

import pytest
from PIL import Image
from docx import Document
from docx.oxml import parse_xml

from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.smart_doc_parser import SmartDocParser
from app.services.word_metafile import MetafileRenderer, preflight_metafile
from tests.metafile_fixtures import wmf_line, emf_line, standard_wmf_text
from tests.test_word_legacy_objects import NS, _image, _save

native = pytest.mark.skipif(sys.platform != 'win32' or not hasattr(Image.core,'drawwmf'), reason='Windows native metafile renderer')


def standard_wmf(storage=1):
    data=bytearray(wmf_line()[22:])
    struct.pack_into('<H',data,0,storage)
    return bytes(data)


@pytest.mark.parametrize('storage',[1,2])
def test_standard_wmf_admits_valid_records_and_exact_display_size(storage):
    info=preflight_metafile(standard_wmf(storage),size_hint=(144,72))
    assert info.kind=='wmf' and (info.width,info.height)==(144,72)


@pytest.mark.parametrize('data',[standard_wmf()[:-2],standard_wmf()+b'xx',standard_wmf()[:18]+struct.pack('<IH',999,0)])
def test_broken_standard_records_are_refused_before_native_decoder(monkeypatch,data):
    from app.services import word_metafile as module
    monkeypatch.setattr(module.subprocess,'Popen',lambda *a,**kw:pytest.fail('No decoder for broken container'))
    with pytest.raises(BadRequestError,match='格式|损坏'):
        MetafileRenderer().render(data,size_hint=(144,72))


@pytest.mark.parametrize('hint',[None,(0,72),(-1,72),(144.5,72),(True,72)])
def test_missing_or_invalid_display_size_is_not_guessed(monkeypatch,hint):
    from app.services import word_metafile as module
    monkeypatch.setattr(module.subprocess,'Popen',lambda *a,**kw:pytest.fail('No native decoder without source size'))
    with pytest.raises(BadRequestError,match='显示尺寸'):
        MetafileRenderer().render(standard_wmf(),size_hint=hint)


@pytest.mark.parametrize('data,hint',[(standard_wmf(),(65536,1)),(wmf_line(width=30000,height=1,inch=60),None),
    (emf_line(frame_width=1_234_722,frame_height=17),None)])
def test_single_native_dimension_cannot_truncate_even_when_total_pixels_fit(monkeypatch,data,hint):
    from app.services import word_metafile as module
    monkeypatch.setattr(module.subprocess,'Popen',lambda *a,**kw:pytest.fail('No native decoder before side-length guard'))
    with pytest.raises(PayloadTooLargeError,match='单边像素'):
        if hint is None:MetafileRenderer().render(data)
        else:MetafileRenderer().render(data,size_hint=hint)


@native
@pytest.mark.parametrize('storage',[1,2])
def test_standard_and_placeable_wmf_render_the_same_drawing(storage):
    expected=MetafileRenderer().render(wmf_line())
    actual=MetafileRenderer().render(standard_wmf(storage),size_hint=(144,72))
    with Image.open(BytesIO(expected)) as left,Image.open(BytesIO(actual)) as right:
        assert right.size==(144,72) and right.tobytes()==left.tobytes()


@native
def test_wmf_font_glyphs_keep_explicit_advance_spacing():
    data=MetafileRenderer().render(standard_wmf_text(),size_hint=(240,50))
    with Image.open(BytesIO(data)) as image:
        gray=image.convert('L')
        columns=[any(gray.getpixel((x,y))<180 for y in range(gray.height)) for x in range(gray.width)]
    runs=sum(value and (index==0 or not columns[index-1]) for index,value in enumerate(columns))
    assert runs==4, 'Four separately positioned wide glyphs must not overlap or collapse.'


def document_with_standard_previews(sizes,kind):
    doc=Document();rid,_=_image(doc,standard_wmf(),'wmf','image/x-wmf')
    p=doc.add_paragraph('1. 对照图像。')
    for width,height in sizes:
        if kind=='vml':
            node=f'<w:pict><v:shape style="width:{width};height:{height}"><v:imagedata r:id="{rid}"/></v:shape></w:pict>'
        else:
            node=f'<w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"><wp:extent cx="{width}" cy="{height}"/><a:blip r:embed="{rid}"/></wp:inline></w:drawing>'
        p.add_run()._r.append(parse_xml(f'<root {NS}>{node}</root>')[0])
    return doc


@native
@pytest.mark.parametrize('kind,sizes',[('vml',[('72pt','36pt'),('36pt','18pt')]),('drawing',[('914400','457200'),('457200','228600')])])
def test_shared_relationship_uses_each_picture_occurrence_size(tmp_path,kind,sizes):
    extracted=SmartDocParser()._parse_docx(_save(document_with_standard_previews(sizes,kind),tmp_path))
    text,images=extracted
    assert text=='1. 对照图像。{{img:0}}{{img:1}}'
    assert len(images)==2 and extracted.metadata['metafile_image_indices']==[0,1]
    for data,size in zip(images,[(144,72),(72,36)]):
        with Image.open(BytesIO(data)) as image:
            assert image.size==size and image.convert('L').getextrema()[0]<200


@native
@pytest.mark.parametrize('width,height,expected',[('2.54cm','12.7mm',(144,72)),('1in','0.5in',(144,72)),
    ('6pc','3pc',(144,72)),('96px','48px',(144,72)),('72.25pt','36.1pt',(145,73))])
def test_vml_physical_units_are_converted_without_integer_truncation(tmp_path,width,height,expected):
    _,images=SmartDocParser()._parse_docx(_save(document_with_standard_previews([(width,height)],'vml'),tmp_path))
    with Image.open(BytesIO(images[0])) as image:assert image.size==expected


@pytest.mark.parametrize('kind,size',[('vml',('100%','36pt')),('vml',('auto','36pt')),('vml',('1e99pt','36pt')),
    ('drawing',('0','914400')),('drawing',('-1','914400')),('drawing',('nan','914400'))])
def test_ambiguous_word_dimensions_fail_before_native_process(tmp_path,monkeypatch,kind,size):
    from app.services import word_metafile as module
    monkeypatch.setattr(module.subprocess,'Popen',lambda *a,**kw:pytest.fail('No native renderer without definite dimensions'))
    with pytest.raises(BadRequestError,match='显示尺寸'):
        SmartDocParser()._parse_docx(_save(document_with_standard_previews([size],kind),tmp_path))
