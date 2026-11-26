"""Physical size survives native image rasterization and exported documents."""
from io import BytesIO
from types import SimpleNamespace

from docx import Document
import fitz
from PIL import Image
import pytest

from app.config import settings
from app.services.exporters.word_exporter import WordExporter
from app.services.exporters.paper_word_exporter import PaperWordExporter
from app.services.exporters.pdf_exporter import PdfExporter
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter
from app.services.exporters.ppt_exporter import PptExporter
from pptx import Presentation


@pytest.mark.parametrize('kind', ['word', 'paper_word', 'pdf', 'paper_pdf'])
@pytest.mark.parametrize('dpi,expected', [(144, 72), (288, 36), (None, 108), (1, 108)])
def test_image_physical_size_is_consistent_across_document_paths(tmp_path, monkeypatch, kind, dpi, expected):
    path = tmp_path / 'q/1/diagram.png'
    path.parent.mkdir(parents=True)
    image = Image.new('RGB', (144, 72), 'blue')
    image.save(path, **({'dpi': (dpi, dpi)} if dpi is not None else {}))
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path))
    row = {'id': 1, 'type': 5, 'difficulty': 3, 'content': 'Diagram {{img:0}}',
           'answer': '', 'images': ['q/1/diagram.png'], 'score': 5}
    paper = SimpleNamespace(title='Paper', total_score=5, time_limit_minutes=10)
    if kind == 'word':
        data = WordExporter(tmp_path, strict=True).export([row])
    elif kind == 'paper_word':
        data = PaperWordExporter().export(paper, [row]).getvalue()
    elif kind == 'pdf':
        data = PdfExporter(tmp_path, strict=True).export([row], watermark=False)
    else:
        data = PaperPdfExporter().export(paper, [row], watermark=False).getvalue()
    if 'word' in kind:
        shape = Document(BytesIO(data)).inline_shapes[0]
        width, height = shape.width.pt, shape.height.pt
    else:
        with fitz.open(stream=data, filetype='pdf') as doc:
            images = [info for page in doc for info in page.get_image_info()]
            assert len(images) == 1
            box = fitz.Rect(images[0]['bbox']); width, height = box.width, box.height
    assert width == pytest.approx(expected, abs=.05)
    assert height == pytest.approx(expected / 2, abs=.05)


def test_ppt_diagram_keeps_physical_size_and_caption_on_the_same_slide(tmp_path):
    path = tmp_path / 'q/1/diagram.png'; path.parent.mkdir(parents=True)
    Image.new('RGB', (144, 432), 'blue').save(path, dpi=(144, 144))
    row = {'id': 1, 'type': 5, 'difficulty': 3,
           'content': '\n'.join('Line ' + str(i) for i in range(7)) + '\nDiagram {{img:0}}',
           'answer': '', 'images': ['q/1/diagram.png']}
    data = PptExporter(tmp_path, strict=True).export([row], watermark=False)
    prs = Presentation(BytesIO(data))
    diagrams = [(slide, shape) for slide in prs.slides for shape in slide.shapes if shape.shape_type == 13]
    assert len(diagrams) == 1
    slide, picture = diagrams[0]
    assert picture.width.pt == pytest.approx(72, abs=.05)
    assert picture.height.pt == pytest.approx(216, abs=.05)
    assert any(shape.has_text_frame and 'Diagram' in shape.text for shape in slide.shapes)
    assert picture.top.inches >= 1.35 and (picture.top + picture.height) / 914400 <= 6.85
