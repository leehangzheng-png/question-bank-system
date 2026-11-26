"""Composite figures retain embedded rasters and remap each relationship once."""
from io import BytesIO
from types import SimpleNamespace

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml.ns import qn
from PIL import Image
import pytest

from app.exceptions import BadRequestError
from app.services.image_container_budget import ImageDecodeBudget
from app.services.word_drawing_fragments import collect_fragments,build_fragment_document
from tests.test_word_drawing_fragments import diagram_document,vector_xml


def png(color):
    out=BytesIO();Image.new('RGB',(20,20),color).save(out,format='PNG');return out.getvalue()


def image_shape(rid,left=800):
    return f'<v:shape style="position:absolute;left:{left};top:100;width:400;height:400"><v:imagedata r:id="{rid}"/></v:shape>'


def fake_part(images):
    return SimpleNamespace(part_related_by=Document().part.part_related_by,
        rels={rid:SimpleNamespace(is_external=False,reltype=RT.IMAGE,
        target_part=SimpleNamespace(blob=data)) for rid,data in images.items()})


def test_relationship_swap_cannot_rewrite_a_previously_remapped_image(tmp_path):
    blue,red=png('blue'),png('red')
    source=fake_part({'rId10':blue,'rId9':red})
    doc=diagram_document(vector_xml(extra=image_shape('rId10')+image_shape('rId9',left=300)))
    fragments=collect_fragments(doc.element.body,part=source,max_images=100,budget=ImageDecodeBudget())
    output=tmp_path/'composite.docx';build_fragment_document(fragments,output)
    result=Document(output)
    nodes=list(result.element.body.iter('{urn:schemas-microsoft-com:vml}imagedata'))
    assert len(nodes)==2
    assert [result.part.rels[node.get(qn('r:id'))].target_part.blob for node in nodes]==[blue,red]


@pytest.mark.parametrize('failure',['missing','external','not_image','broken','ambiguous_size'])
def test_unverified_embedded_picture_rejects_entire_figure(failure):
    source=fake_part({'rId9':png('red')})
    if failure=='missing':source.rels={}
    elif failure=='external':source.rels['rId9'].is_external=True
    elif failure=='not_image':source.rels['rId9'].reltype='oleObject'
    elif failure=='broken':source.rels['rId9'].target_part.blob=b'not an image'
    extra=image_shape('rId9') if failure!='ambiguous_size' else '<v:shape><v:imagedata r:id="rId9"/></v:shape>'
    with pytest.raises(BadRequestError):
        collect_fragments(diagram_document(vector_xml(extra=extra)).element.body,part=source,
            max_images=100,budget=ImageDecodeBudget())
