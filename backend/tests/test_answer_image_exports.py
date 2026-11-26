"""Answer-only pictures belong to the answer section, never the question gallery."""
import io
from types import SimpleNamespace
import fitz
import pytest
from docx import Document
from pptx import Presentation
from app.config import settings
from tests.image_fixtures import make_image
from app.services.exporters.word_exporter import WordExporter
from app.services.exporters.pdf_exporter import PdfExporter
from app.services.exporters.ppt_exporter import PptExporter
from app.services.exporters.paper_word_exporter import PaperWordExporter
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter


@pytest.mark.parametrize('kind', ['word', 'pdf', 'ppt', 'paper_word', 'paper_pdf'])
def test_visual_export_renders_answer_image_only_after_answer_heading(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path))
    path = tmp_path / 'q/1/answer.png'; path.parent.mkdir(parents=True); path.write_bytes(make_image())
    row = dict(id=1, type=5, difficulty=3, content='Draw a triangle', options=None,
               answer='Answer diagram {{img:0}}', explanation='', images=['q/1/answer.png'], score=5)
    paper = SimpleNamespace(title='Paper', total_score=5, time_limit_minutes=10)
    if kind == 'word':
        data = WordExporter(tmp_path, strict=True).export([row])
    elif kind == 'pdf':
        data = PdfExporter(tmp_path, strict=True).export([row], watermark=False)
    elif kind == 'ppt':
        exporter = PptExporter(tmp_path, strict=True)
        hidden = Presentation(io.BytesIO(exporter.export([row], watermark=False, include_answers=False)))
        assert not [s for slide in hidden.slides for s in slide.shapes if s.shape_type == 13]
        prs = Presentation(io.BytesIO(exporter.export([row], watermark=False, include_answers=True)))
        assert len([s for slide in prs.slides for s in slide.shapes if s.shape_type == 13]) == 1
        assert '{{img:' not in ''.join(s.text for slide in prs.slides for s in slide.shapes if s.has_text_frame)
        return
    elif kind == 'paper_word':
        exporter = PaperWordExporter()
        assert not Document(exporter.export(paper, [row], include_answers=False)).inline_shapes
        data = exporter.export(paper, [row], include_answers=True).getvalue()
    else:
        exporter = PaperPdfExporter()
        with fitz.open(stream=exporter.export(paper, [row], include_answers=False, watermark=False).getvalue(), filetype='pdf') as pdf:
            assert sum(len(p.get_image_info()) for p in pdf) == 0
        data = exporter.export(paper, [row], include_answers=True, watermark=False).getvalue()
    if 'word' in kind:
        document = Document(io.BytesIO(data))
        assert len(document.inline_shapes) == 1
        paragraphs = [p for p in document.paragraphs if 'Answer diagram' in p.text]
        assert len(paragraphs) == 1 and len(paragraphs[0]._p.xpath('.//w:drawing')) == 1
        assert '{{img:' not in '\n'.join(p.text for p in document.paragraphs)
    else:
        with fitz.open(stream=data, filetype='pdf') as pdf:
            assert sum(len(p.get_image_info()) for p in pdf) == 1
            assert '{{img:' not in ''.join(p.get_text() for p in pdf)
