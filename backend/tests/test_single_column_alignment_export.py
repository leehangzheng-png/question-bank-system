"""A one-column aligned equation has no inter-column spacing to validate."""
import pytest
from app.services.exporters.word_exporter import WordExporter
from app.services.exporters.pdf_exporter import PdfExporter
from app.services.exporters.ppt_exporter import PptExporter
from app.services.exporters.math_validation import checked_mathml
from app.services.exporters.render_error import ExportRenderError


FORMULA = r'\left\{\begin{aligned}2x-3y=3\\mx+my=-1\end{aligned}\right.'


@pytest.mark.parametrize('format', ['docx','pdf','pptx'])
def test_real_one_column_equation_exports_with_invisible_right_delimiter(tmp_path, format):
    row = dict(type=5,difficulty=3,content=f'求方程组${FORMULA}$的解。',options=[],answer='',explanation='',images=[])
    exporter = {'docx':WordExporter, 'pdf':PdfExporter, 'pptx':PptExporter}[format](tmp_path, strict=True)
    data = exporter.export([row], **({} if format=='docx' else {'watermark':False}))
    assert len(data) > 1000
    assert data.startswith(b'%PDF' if format=='pdf' else b'PK')


def test_two_column_empty_spacing_is_not_silently_accepted(monkeypatch):
    from ziamath import tex
    monkeypatch.setattr(tex, 'tex2mml', lambda *args,**kwargs: '<math><mtable columnspacing=""><mtr><mtd><mi>x</mi></mtd><mtd><mi>y</mi></mtd></mtr></mtable></math>')
    with pytest.raises(ExportRenderError, match='formula_budget'):
        checked_mathml('x',False)


def test_one_column_other_oversized_attributes_still_fail(monkeypatch):
    from ziamath import tex
    monkeypatch.setattr(tex, 'tex2mml', lambda *args,**kwargs: '<math><mtable columnspacing="" rowspacing="999999pt"><mtr><mtd><mi>x</mi></mtd></mtr></mtable></math>')
    with pytest.raises(ExportRenderError, match='formula_budget'):
        checked_mathml('x',False)
