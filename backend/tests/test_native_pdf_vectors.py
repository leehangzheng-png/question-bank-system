"""原生 PDF 路径图形的保留、归属及渲染前预算。"""
import io

import fitz
import pytest
from PIL import Image, ImageChops

from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.smart_doc_parser import SmartDocParser


def _pdf(path, *, rotation=0):
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), '1. Choose the triangle.')
        page.draw_polyline([(80, 130), (160, 130), (120, 90), (80, 130)], color=(0, 0, 0))
        page.insert_text((72, 180), '2. Read the number line.')
        page.draw_line((80, 230), (160, 230), color=(0, 0, 0))
        page.set_rotation(rotation)
        doc.save(path)


@pytest.mark.parametrize('rotation', [0, 90])
def test_vectors_including_flat_lines_are_images_between_questions(tmp_path, rotation):
    path = tmp_path / 'vectors.pdf'
    _pdf(path, rotation=rotation)
    text, images = SmartDocParser()._parse_pdf(path)
    assert len(images) == 2
    assert text.index('1. Choose') < text.index('{{img:0}}') < text.index('2. Read') < text.index('{{img:1}}')
    for data in images:
        image = Image.open(io.BytesIO(data)).convert('RGB')
        assert image.getextrema()[0][0] < 100  # 真正渲染源路径，而不是空白占位图。


@pytest.mark.parametrize('limit', ['images', 'pixels'])
def test_vector_budget_rejected_before_any_render(tmp_path, monkeypatch, limit):
    path = tmp_path / 'vectors.pdf'
    _pdf(path)
    def forbidden(*args, **kwargs):
        pytest.fail('预算超限后不应开始渲染')
    monkeypatch.setattr(fitz.Page, 'get_pixmap', forbidden)
    if limit == 'pixels':
        monkeypatch.setattr(settings, 'SMART_DOC_OCR_TOTAL_PIXELS', 1)
    with pytest.raises(BadRequestError, match='上限|预算'):
        SmartDocParser(max_images=1 if limit == 'images' else 24)._parse_pdf(path)


def test_partly_off_page_path_preserves_visible_segment(tmp_path):
    path = tmp_path / 'clipped.pdf'
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), '1. Read the line.')
        page.draw_line((-10, 120), (160, 120))
        doc.save(path)
    text, images = SmartDocParser()._parse_pdf(path)
    assert len(images) == 1
    assert '{{img:0}}' in text


def test_wide_stroke_is_not_cut_to_path_centerline(tmp_path):
    path = tmp_path / 'wide.pdf'
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), '1. Read the bar.')
        page.draw_line((80, 150), (160, 150), width=50)
        doc.save(path)
    _, images = SmartDocParser()._parse_pdf(path)
    image = Image.open(io.BytesIO(images[0])).convert('RGB')
    assert image.height >= 104
    assert image.getpixel((image.width // 2, 0)) == (255, 255, 255)


def test_diagonal_square_caps_preserve_entire_stroke(tmp_path):
    path = tmp_path / 'square-cap.pdf'
    with fitz.open() as doc:
        page = doc.new_page(width=400, height=400)
        page.draw_line((100, 200), (200, 100), width=100, lineCap=2)
        full = Image.open(io.BytesIO(page.get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes('png'))).convert('RGB')
        doc.save(path)
    _, images = SmartDocParser()._parse_pdf(path)
    cropped = Image.open(io.BytesIO(images[0])).convert('RGB')
    def ink(image):
        return ImageChops.difference(image, Image.new('RGB', image.size, 'white')).getbbox()
    a, b = ink(full), ink(cropped)
    assert (b[2] - b[0], b[3] - b[1]) == (a[2] - a[0], a[3] - a[1])
    assert 0 < b[0] < b[2] < cropped.width
    assert 0 < b[1] < b[3] < cropped.height


def test_native_vector_images_are_checked_against_question_source(tmp_path, monkeypatch):
    from app.services.document_fidelity import prepare_document_preview
    path = tmp_path / 'vectors.pdf'
    _pdf(path)
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(tmp_path / 'uploads'))
    doc = SmartDocParser().parse(path)
    assert doc['extraction']['vector_image_count'] == 2
    assert len(doc['extraction']['source_regions']) == 2
    result = prepare_document_preview(doc, {'mode': 'ai', 'total_count': 2, 'questions': [
        {'content': 'Choose the triangle.', 'options': [], 'answer': '', 'explanation': ''},
        {'content': 'Read the number line.', 'options': [], 'answer': '', 'explanation': ''},
    ]})
    assert result['mode'] == 'heuristic'
    assert '{{img:0}}' in result['questions'][0]['content_full']
    assert '{{img:1}}' in result['questions'][1]['content_full']


def test_multiline_text_block_does_not_move_first_question_graph_to_second(tmp_path):
    path = tmp_path / 'multiline.pdf'
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), '1. Choose value.\n2. Choose another.', fontsize=11)
        page.draw_line((300, 76), (400, 76))
        doc.save(path)
    text, images = SmartDocParser()._parse_pdf(path)
    assert len(images) == 1
    assert text.index('1. Choose') < text.index('{{img:0}}') < text.index('2. Choose')


def test_custom_miter_limit_preserves_entire_acute_join(tmp_path):
    path = tmp_path / 'miter.pdf'
    with fitz.open() as doc:
        page = doc.new_page(width=400, height=400)
        page.draw_polyline([(190, 300), (200, 150), (210, 300)], width=10, lineJoin=0)
        xref = page.get_contents()[0]
        doc.update_stream(xref, doc.xref_stream(xref).replace(b'q', b'q\n100 M', 1))
        full = Image.open(io.BytesIO(page.get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes('png'))).convert('RGB')
        doc.save(path)
    _, images = SmartDocParser()._parse_pdf(path)
    cropped = Image.open(io.BytesIO(images[0])).convert('RGB')
    def ink(image):
        return ImageChops.difference(image, Image.new('RGB', image.size, 'white')).getbbox()
    a, b = ink(full), ink(cropped)
    assert (b[2] - b[0], b[3] - b[1]) == (a[2] - a[0], a[3] - a[1])


def test_source_bitmap_budget_checked_before_payload_and_vector_render(tmp_path, monkeypatch):
    path = tmp_path / 'oversize-source.pdf'
    data = io.BytesIO()
    Image.new('RGB', (20, 20), 'blue').save(data, format='PNG')
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), '1. Read the diagram.')
        page.insert_image(fitz.Rect(100, 100, 110, 110), stream=data.getvalue())
        page.draw_line((100, 105), (160, 105))
        doc.save(path)
    monkeypatch.setattr(settings, 'IMAGE_MAX_FRAME_PIXELS', 100)
    original = fitz.Page.get_text
    def guarded(page, option='text', *args, **kwargs):
        assert option != 'dict', '源图预算必须先于图片载荷提取'
        return original(page, option, *args, **kwargs)
    monkeypatch.setattr(fitz.Page, 'get_text', guarded)
    monkeypatch.setattr(fitz.Page, 'get_pixmap', lambda *a, **kw: pytest.fail('不应渲染超限源图'))
    with pytest.raises(PayloadTooLargeError, match='源图片.*预算'):
        SmartDocParser()._parse_pdf(path)
