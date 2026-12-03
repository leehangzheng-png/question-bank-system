"""EXP-02: formulas have real printed geometry in ordinary and paper output."""
from io import BytesIO
from types import SimpleNamespace

from docx import Document
import fitz
import pytest

from app.config import settings
from app.services.exporters.word_exporter import WordExporter
from app.services.exporters.pdf_exporter import PdfExporter
from app.services.exporters.paper_word_exporter import PaperWordExporter
from app.services.exporters.paper_pdf_exporter import PaperPdfExporter
from app.services.exporters.render_error import ExportRenderError
from app.services.exporters.math_layout import MathRenderer
from app.services.exporters.math_segments import math_segments


def sample_row():
    return dict(id=1, type=5, difficulty=3, subject_name='数学', score=5,
                content=r'计算 $\frac{1}{2}+\sqrt{x^{2}+1}$ 的值。',
                options=[], answer=r'$\frac{3}{2}$',
                explanation=r'由公式 $$a^{2}+b^{2}=c^{2}$$ 得证。', images=[])


PAPER = SimpleNamespace(title='图文公式样卷', total_score=5, time_limit_minutes=30)


@pytest.mark.parametrize('paper', [False, True])
def test_word_prints_formulas_instead_of_latex_source(tmp_path, monkeypatch, paper):
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path))
    data = (PaperWordExporter().export(PAPER, [sample_row()], include_answers=True).getvalue()
            if paper else WordExporter(tmp_path, strict=True).export([sample_row()]))
    doc = Document(BytesIO(data))
    assert len(doc.inline_shapes) == 3, 'stem, answer and explanation formulas must be typeset'
    assert r'\frac' not in '\n'.join(paragraph.text for paragraph in doc.paragraphs)


@pytest.mark.parametrize('paper', [False, True])
def test_pdf_prints_formulas_instead_of_latex_source(tmp_path, monkeypatch, paper):
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path))
    data = (PaperPdfExporter().export(PAPER, [sample_row()], include_answers=True, watermark=False).getvalue()
            if paper else PdfExporter(tmp_path, strict=True).export([sample_row()], watermark=False))
    with fitz.open(stream=data, filetype='pdf') as doc:
        assert r'\frac' not in ''.join(page.get_text() for page in doc)
        assert sum(len(page.get_image_info()) for page in doc) == 3


@pytest.mark.parametrize('formula', [
    r'\unknown{x}', r'\frac{1}', r'\text{中文}',
    r'\href{https://example.com}{x}', r'\hspace{999999999pt}x',
    '{' * 33 + 'x' + '}' * 33, 'x' * 4097,
], ids=['unknown', 'malformed', 'missing_glyph', 'href', 'huge_space', 'depth', 'length'])
def test_unsupported_or_unbounded_math_never_exports_as_success(tmp_path, formula):
    row = sample_row()
    row.update(content='$' + formula + '$', answer='', explanation='')
    with pytest.raises(ExportRenderError, match='formula_(rendering|budget)'):
        WordExporter(tmp_path, strict=True).export([row])


def test_document_formula_occurrence_budget_is_not_bypassed_by_repetition(tmp_path):
    row = sample_row()
    row.update(content='$x$ ' * 2001, answer='', explanation='')
    with pytest.raises(ExportRenderError, match='formula_budget'):
        WordExporter(tmp_path, strict=True).export([row])


def test_paper_cjk_remains_readable_without_truetype_font(tmp_path, monkeypatch):
    from app.services.exporters import paper_pdf_exporter
    import reportlab.pdfbase.ttfonts as ttfonts
    def reject(*args, **kwargs):
        raise ValueError('no usable TrueType CJK font')
    monkeypatch.setattr(ttfonts, 'TTFont', reject)
    monkeypatch.setattr(paper_pdf_exporter, 'TTFont', reject)
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path))
    row = sample_row()
    row.update(content='中文必须完整保留', answer='', explanation='')
    data = PaperPdfExporter().export(PAPER, [row], watermark=False).getvalue()
    with fitz.open(stream=data, filetype='pdf') as doc:
        assert '中文必须完整保留' in ''.join(page.get_text() for page in doc)


@pytest.mark.parametrize('formula', [
    r'\sum_{i=1}^{n}i=\frac{n(n+1)}{2}', r'\sqrt[3]{x}+a_{n}^{2}',
    r'\begin{aligned}a&=b+1\\c&=d\end{aligned}',
    r'f(x)=\begin{cases}x&x>0\\-x&x\leq0\end{cases}',
    r'\begin{pmatrix}1&2\\3&4\end{pmatrix}',
    r'\underbrace{a+b}_{n}', r'\overset{n}{\overbrace{a+b}}',
], ids=['sum', 'root_scripts', 'aligned', 'cases', 'matrix', 'underbrace', 'overbrace'])
def test_common_imported_formulas_produce_nonblank_printable_geometry(formula):
    from PIL import Image, ImageChops
    artwork = MathRenderer().render(formula, display=True)
    with Image.open(BytesIO(artwork.png)) as image:
        assert ImageChops.invert(image.convert('RGB')).getbbox() is not None
        assert image.width >= artwork.width * 2.9
        assert image.height >= artwork.height * 2.9
    assert artwork.width > 0 and artwork.height > 0
    assert -artwork.height < artwork.baseline <= 0


def test_single_math_glyph_is_not_a_blank_svg_reference():
    from PIL import Image, ImageChops
    artwork = MathRenderer().render('x')
    with Image.open(BytesIO(artwork.png)) as image:
        assert ImageChops.invert(image.convert('RGB')).getbbox() is not None


def test_top_level_chinese_text_inside_formula_uses_document_font(tmp_path):
    row=sample_row()
    row.update(content=r'$AE、BE$；$10<a\leq11或-11\leq a<-10$',options=[],answer='',explanation='',images=[])
    word=WordExporter(tmp_path,strict=True).export([row])
    document=Document(BytesIO(word))
    text=''.join(p.text for p in document.paragraphs)
    assert '、' in text and '或' in text and '$' not in text
    assert len(document.inline_shapes)==4


@pytest.mark.parametrize('value,expected', [
    (r'cost \$5 and $x$', [('text', r'cost \$5 and '), ('math', 'x')]),
    ('unmatched $5', [('text', 'unmatched $5')]),
    ('inline $x\n+y$', [('text', 'inline $x\n+y$')]),
    (r'one \(x\) two \[y\]', [('text', 'one '), ('math', 'x'), ('text', ' two '), ('display', 'y')]),
    ('$$x\n+y$$', [('display', 'x\n+y')]),
    (r'escaped \\(x\\)', [('text', r'escaped \\(x\\)')]),
])
def test_math_delimiters_preserve_literal_and_escaped_text(value, expected):
    assert list(math_segments(value)) == expected


@pytest.mark.parametrize('paper', [False, True])
@pytest.mark.parametrize('answers', [False, True])
def test_mixed_chinese_formulas_and_source_images_keep_order_and_visibility(tmp_path, monkeypatch, paper, answers):
    from PIL import Image
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path))
    (tmp_path / 'q/1').mkdir(parents=True)
    Image.new('RGB', (64, 32), 'red').save(tmp_path / 'q/1/diagram.png')
    row = sample_row()
    row.update(content='开始 $\\frac{1}{2}$ 中间 {{img:0}}\n后续 $$x^{2}+1$$ 末尾',
               options=[r'A. 选项 $\sqrt{2}$'], answer=r'ANSWER-SENTINEL $x$',
               explanation=r'EXPLAIN-SENTINEL $\sum_{i=1}^{2}i$', images=['q/1/diagram.png'])
    word = (PaperWordExporter().export(PAPER, [row], include_answers=answers).getvalue()
            if paper else WordExporter(tmp_path, strict=True).export([row]))
    pdf = (PaperPdfExporter().export(PAPER, [row], include_answers=answers, watermark=False).getvalue()
           if paper else PdfExporter(tmp_path, strict=True).export([row], watermark=False))
    visible = answers or not paper
    document = Document(BytesIO(word))
    assert len(document.inline_shapes) == (6 if visible else 4)
    descriptions = [shape._inline.docPr.get('descr', '') for shape in document.inline_shapes]
    assert descriptions[0] == r'LaTeX: \frac{1}{2}' and descriptions[1] == ''
    assert descriptions[2] == 'LaTeX: x^{2}+1'
    assert ('ANSWER-SENTINEL' in '\n'.join(p.text for p in document.paragraphs)) == visible
    with fitz.open(stream=pdf, filetype='pdf') as printed:
        assert sum(len(page.get_image_info()) for page in printed) == (6 if visible else 4)
        text = ''.join(page.get_text() for page in printed)
        for fragment in ('开始', '中间', '后续', '末尾', '选项'):
            assert fragment in text
        assert ('ANSWER-SENTINEL' in text) == visible
        assert ('EXPLAIN-SENTINEL' in text) == visible
        for page in printed:
            for image in page.get_image_info():
                assert page.rect.contains(fitz.Rect(image['bbox']))


def test_pdf_tall_inline_fraction_reserves_space_before_next_line(tmp_path):
    row = sample_row()
    row.update(content='上一行 $\\frac{1}{\\frac{2}{3}}$ 结束\n下一行文字', answer='', explanation='')
    data = PdfExporter(tmp_path).export([row], watermark=False)
    with fitz.open(stream=data, filetype='pdf') as document:
        page = document[1]
        image = page.get_image_info()[0]
        next_line = page.search_for('下一行文字')[0]
        assert image['bbox'][3] <= next_line.y0 + .5, 'inline fraction overlaps following text'


def test_cached_formulas_still_consume_document_pixel_budget(monkeypatch):
    from app.services.exporters import math_layout
    renderer = MathRenderer()
    first = renderer.render(r'\frac{1}{2}')
    monkeypatch.setattr(math_layout, 'MAX_DOCUMENT_PIXELS', first.pixels * 2)
    assert renderer.render(r'\frac{1}{2}').png is first.png
    with pytest.raises(ExportRenderError, match='formula_budget'):
        renderer.render(r'\frac{1}{2}')


def test_formula_character_budget_accepts_exact_limit_and_rejects_one_more():
    renderer = MathRenderer()
    assert renderer.render(' ' * 4095 + 'x').png
    with pytest.raises(ExportRenderError, match='formula_budget'):
        renderer.render(' ' * 4096 + 'x')


def test_png_budget_rejects_before_publishing_artwork(monkeypatch):
    from app.services.exporters import math_layout
    monkeypatch.setattr(math_layout, 'MAX_PNG', 1)
    with pytest.raises(ExportRenderError, match='formula_budget'):
        MathRenderer().render('x')


@pytest.mark.parametrize('paper', [False, True])
def test_no_cjk_font_is_an_explicit_failure(tmp_path, monkeypatch, paper):
    from app.services.exporters import chinese_font
    import reportlab.pdfbase.cidfonts as cidfonts
    monkeypatch.setattr(chinese_font, 'FONT_PATHS', ())
    def reject(*args, **kwargs):
        raise ValueError('CJK not available')
    monkeypatch.setattr(cidfonts, 'UnicodeCIDFont', reject)
    with pytest.raises(ExportRenderError, match='font_rendering'):
        if paper:
            PaperPdfExporter().export(PAPER, [sample_row()], watermark=False)
        else:
            PdfExporter(tmp_path).export([sample_row()], watermark=False)


@pytest.mark.parametrize('fill_lines', [27, 28, 29, 30])
def test_paper_question_header_stays_with_its_first_content_line(tmp_path, monkeypatch, fill_lines):
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path))
    first = sample_row()
    first.update(content='填充行\n' * fill_lines + '最后填充行', answer='', explanation='')
    second = sample_row()
    second.update(content='SECOND-CONTENT\n后续文字', answer='', explanation='')
    data = PaperPdfExporter().export(PAPER, [first, second], watermark=False).getvalue()
    with fitz.open(stream=data, filetype='pdf') as document:
        # 版式改成「题号与题干同段」后，题号不再单独成行；
        # 这里改为断言「题号 2.」与它的首行正文落在同一页。
        content = next(i for i, page in enumerate(document) if page.search_for('SECOND-CONTENT'))
        assert '2.' in document[content].get_text(), 'paper leaves question number on preceding page'


@pytest.mark.parametrize('formula', [r'\mathop{x}+y', r'\mathop{\frac{a}{b}}+y',
    r'\mathrel{a+b}+y', r'\mathbin{a+b}+y', r'\mathopen{a+b}+y',
    r'\begin{array}{|c|c|}a&b\\c&d\end{array}'],
    ids=['mathop', 'nested_mathop', 'mathrel', 'mathbin', 'mathopen', 'array_rules'])
def test_unsupported_structures_never_silently_drop_children_or_rules(tmp_path, formula):
    row = sample_row()
    row.update(content='$' + formula + '$', answer='', explanation='')
    with pytest.raises(ExportRenderError, match='formula_rendering'):
        WordExporter(tmp_path, strict=True).export([row])


@pytest.mark.parametrize('formula', [r'\left(\raise{500pt}{x}\right)',
    r'\left(\raise{1e100pt}{x}\right)', r'\kern{500pt}x', r'\hspace{500pt}x',
    r'\genfrac{}{}{500pt}{}{a}{b}', r'\widehat{' + 'x' * 100 + '}',
    r'\begin{pmatrix}' + r'\\'.join(['x'] * 33) + r'\end{pmatrix}'],
    ids=['raise', 'partial_raise', 'kern', 'hspace', 'fraction_thickness', 'wide_accent', 'tall_matrix'])
def test_manual_dimensions_are_rejected_before_font_layout(tmp_path, monkeypatch, formula):
    import ziamath
    def forbidden(*args, **kwargs):
        pytest.fail('untrusted dimensions reached font assembly before preflight')
    monkeypatch.setattr(ziamath, 'Math', forbidden)
    row = sample_row()
    row.update(content='$' + formula + '$', answer='', explanation='')
    with pytest.raises(ExportRenderError, match='formula_(rendering|budget)'):
        WordExporter(tmp_path, strict=True).export([row])


@pytest.mark.parametrize('formula', [r'x\!y', r'x\thinspace y', r'x\thickspace y',
                                     r'\int_0^1 x\,dx'])
def test_fixed_math_spacing_renders_visible_artwork(formula):
    from PIL import Image
    rendered = MathRenderer().render(formula)
    with Image.open(BytesIO(rendered.png)) as picture:
        low, high = picture.convert('L').getextrema()
        assert low < high
    assert rendered.width > 0 and rendered.height > 0