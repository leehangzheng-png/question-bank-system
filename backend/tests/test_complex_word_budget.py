from io import BytesIO
from docx import Document
from PIL import Image
from app.services.smart_doc_parser import SmartDocParser


def test_default_budget_accepts_a_44_diagram_math_document(tmp_path):
    doc=Document();doc.add_paragraph('1. 根据附图回答问题')
    data=BytesIO();Image.new('RGB',(20,20),'blue').save(data,format='PNG')
    for _ in range(44):
        doc.add_picture(BytesIO(data.getvalue()))
    source=tmp_path/'many-diagrams.docx';doc.save(source)
    text,images=SmartDocParser()._parse_docx(source)
    assert len(images)==44
    assert '{{img:43}}' in text
