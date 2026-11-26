"""扫描检测、坐标题块和OCR预算/失败门禁，模型输出使用确定夹具。"""
import io
from types import SimpleNamespace
import subprocess

import fitz
from PIL import Image
import pytest
from app.exceptions import BadRequestError, PayloadTooLargeError
from app.services.smart_doc_parser import SmartDocParser
from app.services.smart_parse_service import _heuristic_parse
from app.services import pdf_ocr


@pytest.fixture
def limits(monkeypatch):
    limits = SimpleNamespace(SMART_DOC_OCR_MAX_PAGES=20, SMART_DOC_OCR_PAGE_PIXELS=8_000_000,
                             SMART_DOC_OCR_TOTAL_PIXELS=80_000_000, SMART_DOC_OCR_TIMEOUT_SECONDS=120,
                             SMART_DOC_OCR_MAX_REGIONS=80)
    monkeypatch.setattr(pdf_ocr, 'settings', limits)
    return limits


def line(text, x, y):
    return [[[x,y],[x+150,y],[x+150,y+20],[x,y+20]], text, .98]


def scan(path, count=2):
    image = io.BytesIO()
    Image.new('RGB',(600,800),'white').save(image,format='PNG')
    with fitz.open() as document:
        for _ in range(count):
            page = document.new_page(width=600,height=800)
            page.insert_image(page.rect,stream=image.getvalue())
            page.insert_text((10,20),'repeated watermark')
        document.save(path)


def pages():
    return [
        {'page':1,'width':1200,'height':1600,'scale':2,'lines':[
            line('1.考生须知',220,100), line('一、选择题',220,250),
            line('1.第一题',220,300),line('A. 选项甲 B. 选项乙',220,370),
            line('2：第二题',220,700),line('81.2',800,750)]},
        {'page':2,'width':1200,'height':1600,'scale':2,'lines':[
            line('第二题跨页继续说明保留',220,220),line('3.第三题',220,500)]},
    ]


def test_scan_watermark_does_not_count_as_body_text(tmp_path, monkeypatch, limits):
    path = tmp_path/'scan.pdf'
    scan(path)
    called = []
    def recognize(path):
        called.append(path)
        return pages()
    monkeypatch.setattr(pdf_ocr,'recognize_pages',recognize)
    extracted = SmartDocParser()._parse_pdf(path)
    text, images = extracted
    assert len(called) == 1
    assert '第一题' in text and '第三题' in text
    assert '跨页继续说明' in text
    questions = _heuristic_parse(text)
    assert len(questions) == 3
    assert len(images) == 4  # 跨页第二题保留两块源图。
    assert extracted.metadata['question_count'] == 3
    assert extracted.metadata['review_required'] is True
    assert all(q.uncertain for q in questions)
    assert '81.2' in questions[1].content


def test_scan_answers_join_by_number_without_extra_questions(tmp_path, monkeypatch, limits):
    path = tmp_path/'answers.pdf'
    scan(path)
    result = pages()
    result[1]['lines'] = [line('数学试题参考答案',220,200),line('1.解：结果是甲',220,400),line('2.解：结果是乙',220,800)]
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:result)
    extracted = SmartDocParser()._parse_pdf(path)
    questions = _heuristic_parse(extracted[0])
    assert len(questions) == 2
    assert '结果是甲' in questions[0].explanation
    assert '结果是乙' in questions[1].explanation
    assert questions[0].answer == '' and questions[1].answer == ''
    assert len(extracted[1]) == 4


def test_scan_page_budget_rejects_before_ocr(tmp_path, monkeypatch, limits):
    limits.SMART_DOC_OCR_MAX_PAGES=1
    path=tmp_path/'many.pdf'
    scan(path)
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:pytest.fail('Over budget must not OCR'))
    with pytest.raises(PayloadTooLargeError,match='OCR页数'):
        SmartDocParser()._parse_pdf(path)


def test_scan_region_budget_rejects_without_partial_preview(tmp_path, monkeypatch, limits):
    limits.SMART_DOC_OCR_MAX_REGIONS=1
    path=tmp_path/'regions.pdf'
    scan(path)
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:pages())
    with pytest.raises(PayloadTooLargeError,match='区域图片'):
        SmartDocParser()._parse_pdf(path)


def test_scan_no_reliable_number_explicitly_fails(tmp_path, monkeypatch, limits):
    path=tmp_path/'no-number.pdf'
    scan(path,1)
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _: [
        {'page':1,'width':1200,'height':1600,'scale':2,'lines':[line('只有水印，没有可识别题号',220,300)]}])
    with pytest.raises(BadRequestError,match='未识别到可靠题号'):
        SmartDocParser()._parse_pdf(path)


def test_ocr_timeout_is_explicit_and_releases_slot(monkeypatch, limits):
    calls=[]
    def timeout(command, **kwargs):
        calls.append(command)
        assert kwargs['timeout'] == 120 and kwargs.get('shell', False) is False
        raise subprocess.TimeoutExpired(command,120)
    monkeypatch.setattr(subprocess,'run',timeout)
    for _ in range(2):
        with pytest.raises(BadRequestError,match='超时'):
            pdf_ocr.recognize_pages('source.pdf')
    assert len(calls) == 2


def test_reference_table_section_headers_do_not_cut_source_question():
    questions = _heuristic_parse('【题目1】原题{{img:1}}\n解析：参考答案原图\n一、选择题\nA\n{{img:0}}\n【题目2】原题二{{img:2}}')
    assert len(questions) == 2
    assert '{{img:0}}' in questions[0].explanation


def test_image_only_continuation_page_is_preserved(tmp_path, monkeypatch, limits):
    path=tmp_path/'image-continuation.pdf'
    scan(path)
    result=pages()
    result[1]['lines']=[line('图1',400,200),line('3.第三题',220,900)]
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:result)
    extracted=SmartDocParser()._parse_pdf(path)
    assert len(extracted[1])==4
    assert extracted.metadata['question_image_indices']['2']==[1,2]


def test_answer_heading_page_can_precede_first_numbered_answer(tmp_path,monkeypatch,limits):
    path=tmp_path/'late-answers.pdf'
    scan(path,3)
    result=pages()
    result[1]['lines']=[line('数学试题参考答案',220,200)]
    result.append({'page':3,'width':1200,'height':1600,'scale':2,'lines':[line('1.解：第一题的答案',220,300)]})
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:result)
    extracted=SmartDocParser()._parse_pdf(path)
    assert len(_heuristic_parse(extracted[0]))==2
    assert '第一题的答案' in _heuristic_parse(extracted[0])[0].explanation


def test_no_footer_keeps_bottom_questions_and_diagrams():
    page={'page':1,'width':1200,'height':1000,'scale':2,'lines':[line('1. 第一题',200,100),line('2. 页底题',200,930)]}
    regions=pdf_ocr._regions([page])
    assert list(regions)==[1,2]
    assert regions[2][0][2]==1000


def test_answer_mention_is_not_an_answer_heading(tmp_path,monkeypatch,limits):
    path=tmp_path/'answer-mention.pdf'
    scan(path,1)
    result=pages()[:1]
    result[0]['lines'].insert(0,line('参考答案见最后一页',200,180))
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:result)
    extracted=SmartDocParser()._parse_pdf(path)
    assert len(_heuristic_parse(extracted[0]))==2


def test_same_page_questions_before_answer_heading_are_preserved(tmp_path,monkeypatch,limits):
    path=tmp_path/'same-page-answers.pdf'
    scan(path,1)
    result=[{'page':1,'width':1200,'height':1600,'scale':2,'lines':[
        line('1. 原题一',200,200),line('2. 原题二',200,500),line('参考答案',200,900),
        line('1. 解：甲',200,1050),line('2. 解：乙',200,1300)]}]
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:result)
    extracted=SmartDocParser()._parse_pdf(path)
    questions=_heuristic_parse(extracted[0])
    assert len(questions)==2 and len(extracted[1])==4
    assert '甲' in questions[0].explanation and '乙' in questions[1].explanation
    body=[r for r in extracted.metadata['source_regions'] if r['kind']=='question']
    assert all(region['bbox'][3]<=450 for region in body)


def test_scan_detection_only_queries_image_metadata():
    class Page:
        rect=fitz.Rect(0,0,600,800)
        def get_text(self,kind='text'):
            assert kind=='text','Detection must not extract bitmap payload'
            return 'watermark'
        def get_image_info(self):
            return [{'bbox':(0,0,600,800),'width':600,'height':800}]
    assert pdf_ocr.requires_ocr([Page()])


def test_oversized_source_bitmap_rejected_before_ocr(tmp_path,monkeypatch,limits):
    path=tmp_path/'source-budget.pdf'
    scan(path,1)
    monkeypatch.setattr(fitz.Page,'get_image_info',lambda _: [{'bbox':(0,0,600,800),'width':10000,'height':10000}])
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:pytest.fail('Source bitmap budget must be checked first'))
    with pytest.raises(PayloadTooLargeError,match='源图片'):
        SmartDocParser()._parse_pdf(path)


def test_answer_page_cover_title_is_not_previous_question_continuation(tmp_path,monkeypatch,limits):
    path=tmp_path/'answer-cover.pdf'
    scan(path)
    result=pages()
    result[1]['lines']=[line('2026年湖北省初中学业水平考试',200,200),line('数学试题参考答案',200,270),line('1. 解：甲',200,500)]
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:result)
    extracted=SmartDocParser()._parse_pdf(path)
    assert all(region['page']==1 for region in extracted.metadata['source_regions'] if region['kind']=='question')


def test_normal_high_resolution_ten_page_scan_has_separate_source_budget(tmp_path,monkeypatch,limits):
    path=tmp_path/'high-resolution.pdf'
    scan(path,10)
    monkeypatch.setattr(fitz.Page,'get_image_info',lambda _: [{'bbox':(0,0,600,800),'width':2922,'height':4096}])
    result=[{'page':i,'width':1200,'height':1600,'scale':2,'lines':[line(f'{i}. 题目正文',220,200)]} for i in range(1,11)]
    monkeypatch.setattr(pdf_ocr,'recognize_pages',lambda _:result)
    assert SmartDocParser()._parse_pdf(path).metadata['question_count']==10
