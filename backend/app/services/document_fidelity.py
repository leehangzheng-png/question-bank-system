"""文档预览只接受保留逐题源公式与图片的结构化结果。"""
from collections import Counter
import re
from app.exceptions import BadRequestError
from app.services.question_blocks import START, question_blocks
from app.services.smart_parse_service import smart_parse_service, _heuristic_parse
from app.services.question_image_fields import answer_source_text as _answer_source_text, question_image_texts
from app.services.text_source_fidelity import faithful_questions


def _references(text):
    return set(map(int, re.findall(r'\{\{img:(\d+)\}\}', text)))


def _fields(question, include_answer=True):
    return '\n'.join(question_image_texts(question, include_answer=include_answer))


def _formulas(text):
    return Counter(re.findall(r'(?<!\\)\$([^$]+)(?<!\\)\$', text))


def prepare_document_preview(doc, result):
    metadata = doc.get('extraction') or {}
    method = metadata.get('method')
    source = smart_parse_service._clean_text(doc['text'])
    blocks = question_blocks(source)
    bounded = method in ('native_word','native_pdf','local_ocr') and blocks and all(START.match(block) for block in blocks)
    notes = list(metadata.get('warnings') or [])
    source_types = []
    if method == 'native_word' and metadata.get('merged_solution_sections'):
        records = metadata.get('source_question_ids') or []
        if (not bounded or len(records) != len(blocks)
                or [record.get('index') for record in records] != list(range(1,len(blocks)+1))
                or any(record.get('type') not in range(1,6) for record in records)):
            raise BadRequestError('Word合并来源题号不完整，已停止生成预览')
        source_types = [record['type'] for record in records]
    if method == 'local_ocr':
        matches = [re.match(r'^\s*【题目\s*(\d+)】', block) for block in blocks]
        if not bounded or not all(matches):
            raise BadRequestError('OCR来源题号不完整，已停止生成预览')
        numbers = [match.group(1) for match in matches]
        contract = metadata.get('question_image_indices') or {}
        if (not bounded or len(blocks) != metadata.get('question_count')
                or set(numbers) != set(contract)
                or any(_references(block) != set(contract[number]) for block,number in zip(blocks,numbers))
                or set(metadata.get('required_image_indices') or []) != set(range(doc['image_count']))):
            raise BadRequestError('OCR来源题块或原图对应关系不完整，已停止生成预览')

    def faithful(questions):
        if len(questions) != len(blocks):
            return False
        if source_types and [question.get('type') for question in questions] != source_types:
            return False
        if method != 'local_ocr' and not faithful_questions(_heuristic_parse(source), questions):
            return False
        return all(_references(block) == _references(_fields(question))
                   and not (_formulas(block)-_formulas(_fields(question)))
                   for block,question in zip(blocks,questions))

    if bounded and not faithful(result['questions']):
        questions = [smart_parse_service._to_dict(q,index)
                     for index,q in enumerate(_heuristic_parse(source))]
        if not faithful(questions):
            raise BadRequestError('规则识别未通过逐题公式/图片完整性核对，请分段导入并核对原文')
        result = {**result,'questions':questions,'total_count':len(questions),'mode':'heuristic'}
        notes.append('识别结果未通过逐题正文/公式/图片完整性核对，已切换规则识别并保留源内容，请人工核验。')
    used = set()
    for index, question in enumerate(result['questions']):
        references = _references(_fields(question))
        if not references <= set(range(doc['image_count'])):
            raise BadRequestError('题目引用了不存在的来源图片，已停止生成预览')
        used.update(references)
        question['parse_mode'] = result.get('mode','')
        if references & set(metadata.get('legacy_image_indices') or []):
            question['uncertain'] = True
        if method == 'local_ocr':
            question['uncertain'] = True
            question['source_regions'] = [region for region in metadata.get('source_regions',[])
                                          if region['image_index'] in references]
            number = numbers[index]
            qtype = (metadata.get('question_types') or {}).get(number)
            if qtype:
                question['type'] = qtype
                question['type_name'] = {1:'单选题',2:'多选题',3:'判断题',4:'填空题',5:'简答题'}[qtype]
    unassigned = [url for index,url in enumerate(doc['image_urls']) if index not in used]
    if unassigned:
        notes.append(f'有 {len(unassigned)} 张未归属题目的源图片，已单独展示，请核对资料配图及题目归属。')
    return {**result,'warning':'；'.join(filter(None,[result.get('warning',''),*notes])),
            'extraction':metadata,'unassigned_image_urls':unassigned}
