"""Whole-batch output validation and owned native rendering."""
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
import shutil

from PIL import Image
import pytest

from app.exceptions import BadRequestError
from app.services.image_container_budget import ImageDecodeBudget
from app.services.office_conversion import engine_available
from app.services.word_drawings import WordDrawingRenderer
from tests.test_word_drawing_fragments import diagram_document,vector_xml,drawingml_line_xml
from tests.test_word_drawing_images import fake_part,png,image_shape


@pytest.mark.skipif(not engine_available(),reason='需要本机旧 DOC 转换引擎（tools/setup_office_runtime.ps1）')
def test_native_batch_preserves_two_distinct_frames_and_labels(tmp_path,monkeypatch):
    from app.services import word_drawings as module
    original=module.office_workspace
    @contextmanager
    def snapshot(**kwargs):
        with original(**kwargs) as (engine,work):
            yield engine,work
            shutil.copyfile(work/'output/drawings.pdf',tmp_path/'rendered.pdf')
    monkeypatch.setattr(module,'office_workspace',snapshot)
    doc=diagram_document(vector_xml('Q2'),vector_xml('XY',width='96pt',height='48pt'))
    renderer=WordDrawingRenderer(doc.element.body,max_images=100,budget=ImageDecodeBudget())
    nodes=[p._p[0][0] for p in doc.paragraphs]
    images=[renderer.image(node) for node in nodes]
    for data,size in zip(images,[(152,80),(200,104)]):
        with Image.open(BytesIO(data)) as image:
            assert image.size==size and image.convert('L').getextrema()[0]<100
    import fitz
    with fitz.open(tmp_path/'rendered.pdf') as pdf:
        assert len(pdf)==2
        assert 'Q2' in pdf[0].get_text() and 'XY' in pdf[1].get_text()


@pytest.mark.parametrize('failure',['missing','bad_png','wrong_format','wrong_size','extra','timeout'])
def test_invalid_batch_is_rejected_without_partial_result(tmp_path,monkeypatch,failure):
    from app.services import word_drawings as module
    @contextmanager
    def owned(**kwargs):
        work=tmp_path/'work';(work/'output').mkdir(parents=True)
        yield Path('engine'),work
    def run(engine,work,timeout,**kwargs):
        if failure=='timeout':
            import subprocess
            raise subprocess.TimeoutExpired('private path',1)
        size=(1,1) if failure=='wrong_size' else (152,80)
        if failure!='missing':
            data=BytesIO();Image.new('RGB',size,'black').save(data,format='JPEG' if failure=='wrong_format' else 'PNG')
            (work/'output/image-0.png').write_bytes(b'broken' if failure=='bad_png' else data.getvalue())
        if failure=='extra':(work/'output/image-1.png').write_bytes(b'extra')
    monkeypatch.setattr(module,'office_workspace',owned)
    monkeypatch.setattr(module,'run_office',run)
    doc=diagram_document(vector_xml())
    renderer=WordDrawingRenderer(doc.element.body,max_images=100,budget=ImageDecodeBudget())
    with pytest.raises(BadRequestError) as error:
        renderer.image(doc.paragraphs[0]._p[0][0])
    assert 'private path' not in error.value.detail


@pytest.mark.skipif(not engine_available(),reason='需要本机旧 DOC 转换引擎（tools/setup_office_runtime.ps1）')
def test_native_composite_keeps_the_raster_and_vector_layers():
    doc=diagram_document(vector_xml(label='',extra=image_shape('rId9')))
    renderer=WordDrawingRenderer(doc.element.body,part=fake_part({'rId9':png('red')}),
        max_images=100,budget=ImageDecodeBudget())
    data=renderer.image(doc.paragraphs[0]._p[0][0])
    with Image.open(BytesIO(data)) as image:
        assert image.size==(152,80)
        colors=image.convert('RGB')
        assert any(r>200 and g<60 and b<60 for r,g,b in colors.crop((80,10,130,60)).getdata())
        assert any(max(pixel)<80 for pixel in colors.crop((10,10,30,30)).getdata())


@pytest.mark.skipif(not engine_available(),reason='需要本机旧 DOC 转换引擎（tools/setup_office_runtime.ps1）')
@pytest.mark.parametrize('width',[9525,31750])
def test_edge_stroke_is_not_rejected_by_conservative_pdf_bounding_box(width):
    doc=diagram_document(drawingml_line_xml().replace('w="9525"',f'w="{width}"'))
    renderer=WordDrawingRenderer(doc.element.body,max_images=100,budget=ImageDecodeBudget())
    png=renderer.image(doc.paragraphs[0]._p[0][0])
    with Image.open(BytesIO(png)) as image:
        ink=image.convert('L').point(lambda v:255 if v<100 else 0).getbbox()
        assert image.size==(152,80) and ink[0]<=5 and ink[2]>=147


@pytest.mark.skipif(not engine_available(),reason='需要本机旧 DOC 转换引擎（tools/setup_office_runtime.ps1）')
def test_actual_ink_outside_declared_frame_is_still_rejected():
    xml=vector_xml().replace('from="100,100" to="1300,620"','from="-300,360" to="1440,360"')
    doc=diagram_document(xml)
    renderer=WordDrawingRenderer(doc.element.body,max_images=100,budget=ImageDecodeBudget())
    with pytest.raises(BadRequestError):renderer.image(doc.paragraphs[0]._p[0][0])