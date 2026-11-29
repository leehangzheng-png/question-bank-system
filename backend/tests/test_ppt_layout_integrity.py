"""Actual PPTX readers catch dropped legacy pictures/options and overflowing bodies."""
from io import BytesIO

from PIL import Image
from pptx import Presentation
from pptx.util import Inches, Pt
import pytest

from app.services.exporters.ppt_exporter import PptExporter


def question(**changes):
    row = dict(id=1, type=1, difficulty=3, subject_name='数学', content='STEM',
               images=[], options=[], answer='ANSWER-END', explanation='EXPLANATION-END')
    row.update(changes)
    return row


def image_paths(root, count, size=(160, 90)):
    directory = root / 'q/1'
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for index in range(count):
        path = directory / f'{index}.png'
        Image.new('RGB', size, (index * 23 % 255, 100, 180)).save(path)
        paths.append('q/1/' + path.name)
    return paths


def presentation(root, row, strict=True, answers=False):
    return Presentation(BytesIO(PptExporter(root, strict=strict).export(
        [row], watermark=False, include_answers=answers)))


def text_of(prs):
    return '\n'.join(shape.text for slide in prs.slides for shape in slide.shapes if shape.has_text_frame)


def assert_body_bounds(prs):
    for slide in prs.slides:
        body = [shape for shape in slide.shapes
                if shape.top >= Inches(1.1) and shape.top < Inches(6.9)]
        for shape in body:
            assert shape.left >= 0 and shape.left + shape.width <= prs.slide_width
            assert shape.top + shape.height <= Inches(6.85), 'body escapes into footer'
        for first, second in zip(body, body[1:]):
            assert first.top + first.height <= second.top, 'body fields overlap'


@pytest.mark.parametrize('strict', [False, True])
@pytest.mark.parametrize('count', [4, 9])
def test_unmarked_legacy_pictures_all_survive_in_source_order(tmp_path, strict, count):
    paths = image_paths(tmp_path, count)
    prs = presentation(tmp_path, question(images=paths), strict=strict)
    pictures = [shape for slide in prs.slides for shape in slide.shapes if shape.shape_type == 13]
    assert [shape.image.blob for shape in pictures] == [(tmp_path / path).read_bytes() for path in paths]
    assert_body_bounds(prs)


@pytest.mark.parametrize('strict', [False, True])
@pytest.mark.parametrize('marked', [False, True])
def test_more_than_eight_options_are_neither_rejected_nor_truncated(tmp_path, strict, marked):
    paths = image_paths(tmp_path, 1) if marked else []
    row = question(content='STEM {{img:0}}' if marked else 'STEM', images=paths,
        options=[f'{chr(65+i)}. OPTION-{i:02d}-END' for i in range(12)])
    prs = presentation(tmp_path, row, strict=strict)
    text = text_of(prs)
    for index in range(12):
        assert text.count(f'{chr(65+index)}. OPTION-{index:02d}-END') == 1
    assert_body_bounds(prs)


@pytest.mark.parametrize('strict', [False, True])
def test_legacy_long_multiline_stem_reserves_real_line_height(tmp_path, strict):
    prs = presentation(tmp_path, question(content='\n'.join(f'LINE-{i:02d}-END' for i in range(35))), strict=strict)
    text = text_of(prs)
    for index in range(35):
        assert text.count(f'LINE-{index:02d}-END') == 1
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame and 'LINE-' in shape.text:
                assert shape.height >= Pt(24) * len(shape.text.splitlines())
    assert_body_bounds(prs)


def test_legacy_wide_image_is_scaled_inside_slide(tmp_path):
    paths = image_paths(tmp_path, 1, (2200, 40))
    prs = presentation(tmp_path, question(images=paths))
    assert_body_bounds(prs)


def test_long_legacy_question_keeps_answer_and_explanation_on_continuations(tmp_path):
    row = question(content='\n'.join(['长题目内容'] * 35), options=['选项内容'] * 8)
    shown = presentation(tmp_path, row, answers=True)
    hidden = presentation(tmp_path, row, answers=False)
    assert text_of(shown).count('答案：ANSWER-END') == 1
    assert text_of(shown).count('解析：EXPLANATION-END') == 1
    assert 'ANSWER-END' not in text_of(hidden) and 'EXPLANATION-END' not in text_of(hidden)
    assert_body_bounds(shown)


def test_options_after_z_use_readable_unique_labels(tmp_path):
    prs = presentation(tmp_path, question(options=[f'CHOICE-{i:02d}' for i in range(28)]))
    text = text_of(prs)
    assert text.count('Z. CHOICE-25') == 1
    assert text.count('AA. CHOICE-26') == 1 and text.count('AB. CHOICE-27') == 1


def test_ppt_slide_budget_never_writes_a_partial_file(tmp_path, monkeypatch):
    from app.services.exporters.render_error import ExportRenderError
    monkeypatch.setattr(PptExporter, 'MAX_SLIDES', 2, raising=False)
    output = BytesIO()
    with pytest.raises(ExportRenderError, match='layout_limit') as error:
        PptExporter(tmp_path, strict=True).export_to_file([question()] * 3, output, watermark=False)
    assert output.getvalue() == b''
    assert '分批' in error.value.detail and '3 张图片' not in error.value.detail


@pytest.mark.parametrize('character', ['‰', '№', '₧'])
def test_wide_unicode_lines_fit_actual_display_font(tmp_path, character):
    from pathlib import Path
    from PIL import ImageFont
    font_path = Path('C:/Windows/Fonts/msyh.ttc')
    if not font_path.exists():
        pytest.skip('Windows display font regression; other platforms use their CJK candidate')
    font = ImageFont.truetype(str(font_path), 72)
    prs = presentation(tmp_path, question(content=character * 200, options=['NEXT-FIELD']))
    pieces = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame and character in shape.text:
                pieces.extend(shape.text.splitlines())
                for line in shape.text.splitlines():
                    assert font.getlength(line) * 18 / 72 <= shape.width / 12700 - 14.4
    assert ''.join(pieces) == character * 200
    assert_body_bounds(prs)


def test_multiline_subject_cannot_cover_body_or_hide_continuation_label(tmp_path):
    subject = '科目\n' * 30
    prs = presentation(tmp_path, question(subject_name=subject, content='BODY\n' * 30))
    assert len(prs.slides) > 1
    for index, slide in enumerate(prs.slides, 1):
        header = next(shape for shape in slide.shapes if shape.has_text_frame and '第 1 题' in shape.text)
        assert len(header.text.splitlines()) == 1
        assert header.top + header.height <= Inches(1.35)
        if index > 1:
            assert '续' in header.text
        assert subject in slide.notes_slide.notes_text_frame.text


def test_missing_font_glyphs_do_not_underestimate_emoji_fallback(tmp_path):
    from pathlib import Path
    from PIL import ImageFont
    path = Path('C:/Windows/Fonts/seguiemj.ttf')
    if not path.is_file():
        pytest.skip('Windows emoji fallback font regression')
    font = ImageFont.truetype(str(path), 72)
    prs = presentation(tmp_path, question(content='🚀' * 200))
    pieces = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame and '🚀' in shape.text:
                for line in shape.text.splitlines():
                    assert font.getlength(line) * 18 / 72 <= shape.width / 12700 - 14.4
                    pieces.append(line)
    assert ''.join(pieces) == '🚀' * 200


def test_zero_width_text_has_bounded_lines_and_loses_no_codepoints(tmp_path):
    prs = presentation(tmp_path, question(content='\u200d' * 2000))
    lines = [line for slide in prs.slides for shape in slide.shapes
             if shape.has_text_frame and '\u200d' in shape.text for line in shape.text.splitlines()]
    assert ''.join(lines) == '\u200d' * 2000
    assert all(len(line) <= 256 for line in lines)


def test_missing_local_font_still_preserves_bounded_readable_text(tmp_path, monkeypatch):
    from app.services.exporters import ppt_text_layout
    monkeypatch.setattr(ppt_text_layout, 'FONT_CANDIDATES', ())
    prs = presentation(tmp_path, question(content='‰' * 200))
    pieces = [line for slide in prs.slides for shape in slide.shapes
              if shape.has_text_frame and '‰' in shape.text for line in shape.text.splitlines()]
    assert ''.join(pieces) == '‰' * 200
    # Three-em fallback fits even the wide symbols that exposed the original bug.
    assert all(len(line) * 18 * 3 < 813.6 for line in pieces)
    assert_body_bounds(prs)


def test_missing_local_font_is_announced_not_silent(monkeypatch):
    """退回估算换行会改变断词位置，必须留痕：否则容器/CI 上的排版差异无从查起。"""
    from loguru import logger
    from app.services.exporters import ppt_text_layout
    monkeypatch.setattr(ppt_text_layout, 'FONT_CANDIDATES', ())
    messages = []
    sink = logger.add(lambda message: messages.append(str(message)), format='{message}')
    try:
        layout = ppt_text_layout.TextLayout()
    finally:
        logger.remove(sink)
    assert layout.font is None
    assert '字体度量' in '\n'.join(messages)


def test_math_is_rendered_in_all_visible_fields_and_source_is_retained(tmp_path):
    row=question(content=r'先算 $\frac{1}{2}$ 再算 $x^2$，末尾文字',
                 options=[r'A. $\sqrt{3}$',r'B. $\angle ABC$'],
                 answer=r'$\frac{3}{4}$',explanation=r'因此 $x=1$')
    prs=presentation(tmp_path,row,answers=True)
    pictures=[s for slide in prs.slides for s in slide.shapes if s.shape_type==13]
    assert len(pictures)==6
    assert '$' not in text_of(prs) and r'\frac' not in text_of(prs)
    descriptions=[s._element.nvPicPr.cNvPr.get('descr') for s in pictures]
    assert descriptions==[r'\frac{1}{2}',r'x^2',r'\sqrt{3}',r'\angle ABC',r'\frac{3}{4}',r'x=1']
    assert '先算' in text_of(prs) and '末尾文字' in text_of(prs)
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.shape_type==13:
                assert shape.left>=0 and shape.left+shape.width<=prs.slide_width
                assert shape.top>=Inches(1.35) and shape.top+shape.height<=Inches(6.85)


def test_invalid_ppt_math_never_publishes_partial_source(tmp_path):
    from app.services.exporters.render_error import ExportRenderError
    output=BytesIO()
    with pytest.raises(ExportRenderError):
        PptExporter(tmp_path,strict=True).export_to_file([question(content=r'$\notacommand{a}$')],output)
    assert output.getvalue()==b''


def test_inline_text_cannot_autogrow_over_next_math_row(tmp_path):
    from pptx.enum.text import MSO_AUTO_SIZE
    prs=presentation(tmp_path,question(content='BC于点B，CD$\\perp$BC于点C，点E在线段BC上，且AE$\\perp$DE。'))
    body=[s for slide in prs.slides for s in slide.shapes if s.has_text_frame and s.top>=Inches(1.35) and s.top<Inches(6.85)]
    assert body
    assert all(s.text_frame.auto_size==MSO_AUTO_SIZE.NONE for s in body)
