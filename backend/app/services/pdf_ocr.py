"""扫描PDF离线OCR、题号边界与保真原题区域，文字结果必须人工核验。"""
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading

import fitz
from app.config import settings
from app.exceptions import BadRequestError, PayloadTooLargeError

_SLOT = threading.BoundedSemaphore(1)
NUMBER = re.compile(r'^\s*(\d{1,3})\s*[.．、:：]\s*')
SECTION = re.compile(r'^[一二三四五六七八九十]+\s*[、.．]\s*(?:选择|单选|多选|填空|解答|简答|判断)题')


def requires_ocr(document) -> bool:
    texts = [page.get_text().strip() for page in document]
    for page, text in zip(document, texts):
        largest = max((fitz.Rect(info['bbox']).get_area() / page.rect.get_area()
                       for info in page.get_image_info()), default=0)
        if largest >= 0.45 and (len(text) < 300 or texts.count(text) > 1):
            return True
    return False


def recognize_pages(path):
    if not _SLOT.acquire(timeout=2):
        raise BadRequestError('本地OCR正在处理其他文档，请稍后重试')
    try:
        with tempfile.TemporaryDirectory(prefix='question-ocr-') as directory:
            output = Path(directory) / 'pages.json'
            try:
                subprocess.run([sys.executable, str(Path(__file__).with_name('pdf_ocr_worker.py')),
                                str(path), str(output), str(settings.SMART_DOC_OCR_PAGE_PIXELS),
                                str(settings.SMART_DOC_OCR_TOTAL_PIXELS)],
                               timeout=settings.SMART_DOC_OCR_TIMEOUT_SECONDS, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except subprocess.TimeoutExpired as exc:
                raise BadRequestError('本地OCR处理超时，请拆分扫描PDF后重试') from exc
            except (subprocess.CalledProcessError, OSError) as exc:
                raise BadRequestError('本地OCR失败，请确认已安装OCR依赖并且PDF可正常渲染') from exc
            if not output.is_file() or output.stat().st_size > 4 * 1024 * 1024:
                raise BadRequestError('OCR输出缺失或超过安全上限')
            return json.loads(output.read_text(encoding='utf-8'))
    finally:
        _SLOT.release()


def _noise(text):
    return bool(re.search(r'湖北微教育|微信扫描关注|数学试题(?:参考答案)?第\s*\d+\s*页', text))


def _bounds(line):
    return (min(p[0] for p in line[0]), min(p[1] for p in line[0]),
            max(p[0] for p in line[0]), max(p[1] for p in line[0]))


def _regions(pages, *, answers=False, valid_numbers=None):
    result = {}
    current = None
    previous_number = 0
    for page in pages:
        lines = sorted([line for line in page['lines'] if line[1].strip() and not _noise(line[1])],
                       key=lambda line: (_bounds(line)[1], _bounds(line)[0]))
        footer = min((_bounds(line)[1] for line in page['lines']
                      if re.fullmatch(r'\s*(?:数学试题(?:参考答案)?\s*)?第\s*\d+\s*页(?:\s*[（(]?共\s*\d+\s*页[)）]?)?\s*', line[1])
                      and _bounds(line)[1] > page['height']*.7), default=page.get('region_bottom',page['height']))
        sections = [line for line in lines if SECTION.match(line[1])]
        first_section = min((_bounds(line)[1] for line in sections), default=0)
        lower_bound = first_section if not answers and previous_number == 0 else 0
        candidates = []
        for line in lines:
            match = NUMBER.match(line[1])
            x, y, _, _ = _bounds(line)
            if not match or x > page['width']*.35 or y < lower_bound or y >= footer:
                continue
            number = int(match.group(1))
            tail = line[1][match.end():]
            if number <= previous_number or not 1 <= number <= 500:
                continue
            if valid_numbers is not None and number not in valid_numbers:
                continue
            if not answers and (not tail or re.fullmatch(r'[\d.]+', tail)):
                continue
            previous_number = number
            candidates.append((number, line))
        # 跨页题干/解析，保留下一题之前的正文区域。
        first_y = _bounds(candidates[0][1])[1] if candidates else footer
        continuation = [line for line in lines if _bounds(line)[1] < first_y-8
                        and _bounds(line)[1] > page['height']*.1
                        and len(line[1]) > 8 and not SECTION.match(line[1])]
        if current is not None and (continuation or first_y > page['height']*.15):
            # 短图注或纯图也可能是跨页题干，不能用长文字的有无决定是否保图。
            result[current].append((page, 0, first_y-6, continuation))
        for index, (number, line) in enumerate(candidates):
            y = _bounds(line)[1]
            end = _bounds(candidates[index+1][1])[1]-6 if index+1 < len(candidates) else footer
            region_lines = [item for item in lines if y-6 <= _bounds(item)[1] < end
                            and not SECTION.match(item[1])]
            result[number] = [(page, max(0,y-30), end, region_lines)]
            current = number
    return result


def extract_scan_document(path, document):
    if len(document) > settings.SMART_DOC_OCR_MAX_PAGES:
        raise PayloadTooLargeError(f'扫描PDF超过本地OCR页数上限 {settings.SMART_DOC_OCR_MAX_PAGES}，请拆分导入')
    total_pixels = 0
    from app.services.pdf_source_budget import check_pdf_source_budget
    check_pdf_source_budget(document)
    for page in document:
        area = page.rect.get_area()
        if not math.isfinite(area) or area <= 0:
            raise BadRequestError('扫描PDF页面尺寸无效')
        scale = min(2.0, (settings.SMART_DOC_OCR_PAGE_PIXELS/area)**.5*.99)
        pixels = math.ceil(page.rect.width*scale)*math.ceil(page.rect.height*scale)
        total_pixels += pixels
        if pixels > settings.SMART_DOC_OCR_PAGE_PIXELS or total_pixels > settings.SMART_DOC_OCR_TOTAL_PIXELS:
            raise PayloadTooLargeError('扫描PDF渲染像素超过本地OCR预算，请拆分导入')
    pages = recognize_pages(path)
    if len(pages) != len(document):
        raise BadRequestError('OCR页面数量与原PDF不一致')
    answer_heading = next(((index,_bounds(line)[1]) for index,page in enumerate(pages)
                           for line in sorted(page['lines'],key=lambda item:_bounds(item)[1])
                           if re.fullmatch(r'[^\d请见参阅详查]{0,30}(?:参考答案|答案与解析|试题答案)(?:及解析|与解析|及评分标准|评分标准)?',line[1].strip())),None)
    body_pages, answer_pages = pages, []
    if answer_heading:
        index,y = answer_heading
        first = pages[index]
        before = [line for line in first['lines'] if _bounds(line)[1] < y]
        after = [line for line in first['lines'] if _bounds(line)[1] >= y]
        has_body = before and (y > first['height']*.3 or any(NUMBER.match(line[1]) for line in before))
        body_pages = pages[:index] + ([{**first,'lines':before,'region_bottom':max(0,y-6)}] if has_body else [])
        answer_pages = [{**first,'lines':after}, *pages[index+1:]]
    questions = _regions(body_pages)
    if not questions:
        raise BadRequestError('扫描PDF未识别到可靠题号，已停止生成题目；请核对扫描质量或分段导入')
    answers = _regions(answer_pages, answers=True, valid_numbers=set(questions))
    images = []
    sources = []
    warnings = ['扫描PDF已使用本地OCR。题干公式、图片选项及解析以附带原图为核对依据；OCR文字和答案必须人工核验。']
    numbers = sorted(questions)
    if numbers != list(range(1, numbers[-1]+1)):
        warnings.append('题号不连续，可能漏识别，请逐页核对源图。')

    def attach(regions, kind, number):
        parts = []
        for page, top, bottom, lines in regions:
            if len(images) >= settings.SMART_DOC_OCR_MAX_REGIONS:
                raise PayloadTooLargeError('OCR题目/解析区域图片超过上限，请拆分导入')
            source_page = document[page['page']-1]
            scale = page.get('scale', page['width']/source_page.rect.width)
            clip = fitz.Rect(0, top/scale, source_page.rect.width, bottom/scale) & source_page.rect
            if clip.is_empty or clip.get_area()*scale*scale > settings.SMART_DOC_OCR_PAGE_PIXELS:
                raise BadRequestError('OCR区域坐标无效或超过像素上限')
            image = source_page.get_pixmap(matrix=fitz.Matrix(scale,scale), clip=clip, alpha=False).tobytes('png')
            fitz.TOOLS.store_shrink(100)
            index = len(images)
            images.append(image)
            sources.append({'image_index':index,'page':page['page'],'number':number,'kind':kind,
                            'bbox':[round(value,2) for value in clip]})
            text = '\n'.join(line[1] for line in lines)
            text = NUMBER.sub('',text,count=1)
            if kind == 'question':
                for option in page.get('graphic_options',{}).get(str(number),[]):
                    if len(images) >= settings.SMART_DOC_OCR_MAX_REGIONS:
                        raise PayloadTooLargeError('OCR图形选项图片超过上限，请拆分导入')
                    box = fitz.Rect(*(value/scale for value in option['bbox'])) & source_page.rect
                    if box.is_empty or box.get_area()*scale*scale > settings.SMART_DOC_OCR_PAGE_PIXELS:
                        raise BadRequestError('OCR图形选项坐标无效')
                    data = source_page.get_pixmap(matrix=fitz.Matrix(scale,scale),clip=box,alpha=False).tobytes('png')
                    crop_index = len(images)
                    images.append(data)
                    sources.append({'image_index':crop_index,'page':page['page'],'number':number,'kind':'question',
                                    'bbox':[round(value,2) for value in box]})
                    label = option['label']
                    text = re.sub(r'(?<!\S)'+label+r'[.．、。](?=\s|$)',
                                  lambda _:label+f'. {{{{img:{crop_index}}}}}',text,count=1)
            parts.extend([text, f'{{{{img:{index}}}}}'])
        return '\n'.join(parts)

    # 选择题参考答案表仅作为共享核对图，不把OCR字母当作已确认答案。
    table = None
    if answer_pages and answers:
        page = answer_pages[0]
        first = min((top for regions in answers.values() for p, top, _, _ in regions if p['page']==page['page']), default=0)
        table_lines = [line for line in page['lines'] if page['height']*.15 < _bounds(line)[1] < first and not _noise(line[1])]
        if table_lines and min(answers) > 1:
            table = attach([(page, max(0,min(_bounds(line)[1] for line in table_lines)-10),first,table_lines)], 'answer_table', None)
    texts = []
    question_indices = {}
    question_types = {}
    qtype = 5
    for page in body_pages:
        events = [(_bounds(line)[1], 'section', line[1]) for line in page['lines'] if SECTION.match(line[1])]
        events.extend((regions[0][1]+30, 'question', number) for number,regions in questions.items()
                      if regions[0][0]['page']==page['page'])
        for _, kind, value in sorted(events, key=lambda event:event[0]):
            if kind == 'section':
                qtype = 2 if '多选' in value else 1 if '选择' in value or '单选' in value else 4 if '填空' in value else 3 if '判断' in value else 5
            else:
                question_types[str(value)] = qtype
    for number, regions in questions.items():
        content = attach(regions,'question',number)
        explanation = attach(answers[number],'explanation',number) if number in answers else (
            table if table and number < min(answers) else '')
        text = f'【题目{number}】{content}' + (f'\n解析：参考答案原图，需人工核验。\n{explanation}' if explanation else '')
        question_indices[str(number)] = list(dict.fromkeys(map(int,re.findall(r'\{\{img:(\d+)\}\}',text))))
        texts.append(text)
    metadata = {'method':'local_ocr','page_count':len(pages),'question_count':len(questions),
                'source_regions':sources,'required_image_indices':list(range(len(images))),
                'warnings':warnings,'review_required':True,'question_image_indices':question_indices}
    metadata['question_types'] = question_types
    if pages and all(page.get('math_ocr') for page in pages):
        from app.services.math_ocr import ENGINE
        metadata['math_ocr'] = {'engine':ENGINE,
            **{key:sum(page['math_ocr'][key] for page in pages)
               for key in ('formula_count','formula_fallback_count')}}
        warnings.append('已使用离线数学公式OCR；无法可靠解析的公式标记为“公式见原题图”，请逐题核对。')
    return '\n'.join(texts), images, metadata
