"""逐题视觉校对；保留原图、原答案及未通过检查的原始预览。"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from io import BytesIO
import json
import re
from pathlib import Path

from PIL import Image
from loguru import logger
from app.config import settings
from app.exceptions import BadRequestError
from app.services.document_fidelity import _fields, _formulas, _references
from app.services.image_validation import read_image_limited, validate_image
from app.services.llm_client import LLMClient, ImageInput
from app.services.option_image_crops import crop_options, describe_regions
from app.services.smart_parse_service import smart_parse_service, SYSTEM_PROMPT, _re_futu, _heuristic_parse
from app.services.text_source_fidelity import native_text_retained


def vision_configured() -> bool:
    key = settings.VISION_AI_API_KEY
    return bool(key.get_secret_value() if hasattr(key,'get_secret_value') else key)


async def parse_document_text(text: str, timeout: float) -> dict:
    """文字AI与视觉阶段共享文档期限，文字超时后立即返回完整规则预览。"""
    try:
        if timeout <= 0:
            raise TimeoutError
        async with asyncio.timeout(timeout):
            return await smart_parse_service.parse(text)
    except TimeoutError:
        source = smart_parse_service._clean_text(text.strip())
        questions = [smart_parse_service._to_dict(q,index) for index,q in enumerate(_heuristic_parse(source))]
        return {'questions':questions, 'total_count':len(questions), 'mode':'heuristic',
                'expected_count':smart_parse_service._count_expected(source),
                'warning':'文字AI达到本次文档等待期限，已保留完整规则预览，请人工核验。'}


def load_images(doc: dict, indices: list[int]) -> list[ImageInput]:
    """读取本次会话已有图片，创建受限请求副本，不覆盖原图；在线程中调用。"""
    session_id = doc['session_id']
    if not re.fullmatch(r'[0-9a-f]{32}', session_id):
        raise ValueError('invalid source session')
    if len(indices) > 8:
        raise ValueError('too many source images for one question')
    root = Path(settings.UPLOAD_DIR).resolve()
    directory = root/'smart_doc'/session_id
    if directory.is_symlink() or not directory.resolve().is_relative_to(root):
        raise ValueError('invalid source directory')
    images = []
    size = 0
    for index in indices:
        if (index < 0 or index >= doc['image_count']
                or doc['image_urls'][index] != f'/uploads/smart_doc/{session_id}/img_{index}.png'):
            raise ValueError('source image belongs to another session')
        path = directory/f'img_{index}.png'
        if path.is_symlink() or path.resolve().parent != directory.resolve():
            raise ValueError('invalid source file')
        with path.open('rb') as stream:
            data = read_image_limited(stream)
        validate_image(data)
        with Image.open(BytesIO(data)) as source:
            if getattr(source, 'n_frames', 1) != 1:
                raise ValueError('animated source requires manual review')
            source.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
            rgba = source.convert('RGBA')
            image = Image.new('RGB', rgba.size, 'white')
            image.paste(rgba, mask=rgba.getchannel('A'))
            encoded = BytesIO()
            image.save(encoded, format='JPEG', quality=92)
            content = encoded.getvalue()
        if len(content) > 2*1024*1024:
            raise ValueError('source image request copy too large')
        size += len(content)
        if size > 8*1024*1024:
            raise ValueError('question image request too large')
        images.append((f'[附图{index}]', 'image/jpeg', content))
    return images


def _candidate(raw: str, original: dict, method: str) -> dict:
    """视觉允许修正OCR公式；Word原生公式及逐题图片仍必须保留。"""
    # 视觉不能借助截断抢救把不完整JSON当作整题成功。
    cleaned = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', raw).strip()
    items = json.loads(cleaned)
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ValueError('expected exactly one complete question')
    item = items[0]
    if (not isinstance(item.get('content'), str) or len(item['content'].strip()) < 5
            or item.get('type') not in (1,2,3,4,5)
            or (item.get('options') is not None
                and (not isinstance(item['options'], list)
                     or not all(isinstance(option,str) for option in item['options'])))
            or not isinstance(item.get('explanation',''), str)):
        raise ValueError('invalid question fields')
    # 本次识别聚焦题干/选项/原卷解析；答案始终沿用原值并等待人工核验。
    if item.get('answer') not in ('', None):
        raise ValueError('visual recognition cannot provide an inferred answer')
    for field in ('content','explanation'):
        item[field] = _re_futu.sub(r'{{img:\1}}', item.get(field,''))
    if item.get('options'):
        item['options'] = [_re_futu.sub(r'{{img:\1}}', option) for option in item['options']]
    if method == 'local_ocr':
        # 原图引用来自程序定位，模型漏写标记不能丢失原图。
        # 只补回同字段原引用；新引用、跨字段移动仍拒绝。
        def keep_anchors(source: str, target: str) -> str:
            old_refs, new_refs = _references(source), _references(target)
            if new_refs - old_refs:
                raise ValueError('source image field ownership changed')
            missing = ''.join(f' {{{{img:{index}}}}}' for index in sorted(old_refs-new_refs))
            return target+missing
        source_content, source_explanation = original.get('content_full',''),original.get('explanation','')
        source_options = original.get('options') or []
        regions = original.get('source_regions') or []
        original_refs = _references(_fields(original,False))
        # 完整区域坐标比OCR误切的字段可靠；整题图始终属题干，答案图区属解析。
        if (regions and len(regions)==len(original_refs)
                and {r.get('image_index') for r in regions}==original_refs
                and all(r.get('kind') in ('question','explanation','answer_table') for r in regions)):
            source_content = ''.join(f'{{{{img:{r["image_index"]}}}}}' for r in regions if r['kind']=='question')
            source_explanation = ''.join(f'{{{{img:{r["image_index"]}}}}}' for r in regions if r['kind']!='question')
            source_options = []
        item['content'] = keep_anchors(source_content,item['content'])
        item['explanation'] = keep_anchors(source_explanation,item['explanation'])
        options = item.get('options') or []
        for index,option in enumerate(options):
            options[index] = keep_anchors(source_options[index] if index<len(source_options) else '',option)
        if any(_references(option) for option in source_options[len(options):]):
            raise ValueError('source image option missing')
    parsed = smart_parse_service._parse_response(json.dumps([item], ensure_ascii=False))
    if len(parsed) != 1:
        raise ValueError('invalid structured question')
    candidate = smart_parse_service._to_dict(parsed[0], original['index']-1)
    # 完整性检查针对最终候选：视觉响应按契约留空答案，不能将尚未恢复的
    # 原答案公式误判为丢失。题型变化时仍留空，模型答案在上方已明确拒绝。
    candidate['answer'] = original.get('answer','') if candidate['type']==original['type'] else ''
    if _references(_fields(candidate)) != _references(_fields(original)):
        raise ValueError('source image ownership changed')
    if method != 'local_ocr':
        if (not native_text_retained(original.get('content_full',''), candidate['content_full'])
                or not native_text_retained(original.get('explanation',''), candidate.get('explanation',''))
                or any(not native_text_retained(source, target) for source, target in
                       zip(original.get('options') or [], candidate.get('options') or []))
                or len(candidate.get('options') or []) < len(original.get('options') or [])):
            raise ValueError('native source text missing or rewritten')
        if _formulas(_fields(original)) - _formulas(_fields(candidate)):
            raise ValueError('native source formula missing')
        old_fields = [original.get('content_full',''), *(original.get('options') or []), original.get('explanation','')]
        new_fields = [candidate.get('content_full',''), *(candidate.get('options') or []), candidate.get('explanation','')]
        if [_references(field) for field in old_fields] != [_references(field) for field in new_fields]:
            raise ValueError('native image field ownership changed')
        if any(_formulas(source)-_formulas(target) for source,target in zip(old_fields,new_fields)):
            raise ValueError('native formula field ownership changed')
    if candidate['type'] in (1,2) and len(candidate['options'] or []) < 2:
        raise ValueError('choice options missing')
    if candidate['type'] in (1,2) and any(
            not re.sub(r'^\s*[A-Za-z]\s*[.．、:：)）]\s*','',option).strip()
            for option in candidate['options']):
        raise ValueError('choice option content missing')
    return {**original, **candidate, 'uncertain':True, 'vision_status':'recognized',
            'vision_original_content':original.get('content_full','')}


def _graphic_candidate(raw: str, original: dict, method: str, doc: dict,
                       images: list[ImageInput]) -> tuple[dict,list[dict]]:
    cleaned = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', raw).strip()
    items = json.loads(cleaned)
    if not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict):
        raise ValueError('expected one question')
    item = items[0]
    locations = item.pop('option_images',None)
    if not locations:
        return _candidate(raw,original,method), []
    options = item.get('options')
    if item.get('type') not in (1,2) or not isinstance(options,list) or not all(isinstance(o,str) for o in options):
        raise ValueError('graphic options need choice fields')
    indices = _references(_fields(original,False))
    allowed = _references(original.get('content_full','')) | _references('\n'.join(original.get('options') or []))
    if not isinstance(locations,list) or any(not isinstance(loc,dict) or loc.get('image_index') not in allowed for loc in locations):
        raise ValueError('graphic source belongs to another field/question')
    labels = {loc.get('label') for loc in locations}
    for index,option in enumerate(options):
        if not re.sub(r'^\s*[A-Za-z]\s*[.．、:：)）]\s*','',option).strip():
            if chr(65+index) not in labels:
                raise ValueError('missing graphic option')
            options[index] = chr(65+index)+'. [图形选项]'
    # First preserve existing source anchors/formulas; only verified crops may add new ones.
    candidate = _candidate(json.dumps(items,ensure_ascii=False),original,method)
    sizes = {}
    for label,_,data in images:
        index = int(re.fullmatch(r'\[附图(\d+)\]',label).group(1))
        with Image.open(BytesIO(data)) as request_image:
            sizes[index] = request_image.size
    sources = {}
    directory = Path(settings.UPLOAD_DIR).resolve()/'smart_doc'/doc['session_id']
    for index in {loc['image_index'] for loc in locations}:
        if type(index) is not int or index not in indices:
            raise ValueError('invalid graphic source')
        # load_images already checked canonical session URLs, symlinks, magic bytes and budget.
        path = directory/f'img_{index}.png'
        if path.is_symlink() or path.resolve().parent!=directory.resolve():
            raise ValueError('invalid crop source file')
        with path.open('rb') as stream:
            sources[index] = read_image_limited(stream)
    crops = crop_options(sources,sizes,locations,len(options))
    return candidate,crops


def _publish_crops(doc: dict, candidate: dict, crops: list[dict], method: str) -> dict:
    from app.services.document_image_budget import document_image_budget
    if not crops:
        return candidate
    # The lock covers all writes and their rollback, including derived option images.
    with document_image_budget(doc['session_id'], sum(len(crop['data']) for crop in crops)):
        return _publish_crops_locked(doc, candidate, crops, method)


def _publish_crops_locked(doc: dict, candidate: dict, crops: list[dict], method: str) -> dict:
    """Called serially after concurrent inference; all-or-none per question, exclusive files."""
    if not crops:
        return candidate
    start = doc['image_count']
    image_limit=settings.SMART_DOC_OCR_MAX_REGIONS if method=='local_ocr' else settings.SMART_DOC_MAX_IMAGES
    if start+len(crops)>image_limit:
        raise ValueError('derived image budget exceeded')
    root = Path(settings.UPLOAD_DIR).resolve()
    directory = root/'smart_doc'/doc['session_id']
    if directory.is_symlink() or not directory.resolve().is_relative_to(root):
        raise ValueError('invalid crop directory')
    created=[]; urls=[]; regions=[]
    updated=deepcopy(candidate)
    try:
        for offset,crop in enumerate(crops):
            index=start+offset; path=directory/f'img_{index}.png'
            with path.open('xb') as stream:
                created.append(path)
                stream.write(crop['data'])
            urls.append(f'/uploads/smart_doc/{doc["session_id"]}/img_{index}.png')
            regions.append({key:value for key,value in crop.items() if key!='data'} | {'image_index':index})
            option_index=ord(crop['label'])-65
            text=updated['options'][option_index]
            text=re.sub(r'^\s*[A-H]\s*[.．、:：)）]\s*','',text).strip()
            if text=='[图形选项]':text=''
            updated['options'][option_index]=f'{crop["label"]}. '+(text+' ' if text else '')+f'{{{{img:{index}}}}}'
        if method=='local_ocr':
            parent_regions={r['image_index']:r.get('kind') for r in updated.get('source_regions',[])}
            for parent in sorted({crop['parent_image_index'] for crop in crops}):
                anchor=f'{{{{img:{parent}}}}}'
                if parent_regions.get(parent)=='question' and anchor in updated['content_full']:
                    updated['content_full']=updated['content_full'].replace(anchor,'').strip()
                    updated['content']=updated['content_full'][:100]
                    updated['explanation']=(updated.get('explanation','')+'\n来源核对（原始整题图）：'+anchor).strip()
        updated['option_image_regions']=regions
        updated['option_image_status']='extracted_review_required'
        doc['image_urls'].extend(urls)
        doc['image_count']+=len(crops)
        return updated
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise


def _describe_sources(doc: dict, original: dict, dimensions: list[dict]) -> list[dict]:
    if original['type'] not in (1,2):return []
    allowed=_references(original.get('content_full','')) | _references('\n'.join(original.get('options') or []))
    directory=Path(settings.UPLOAD_DIR).resolve()/'smart_doc'/doc['session_id']
    result=[]
    for entry in dimensions:
        if entry['image_index'] not in allowed:continue
        path=directory/f'img_{entry["image_index"]}.png'
        if path.is_symlink() or path.resolve().parent!=directory.resolve():raise ValueError('invalid candidate source')
        with path.open('rb') as stream:data=read_image_limited(stream)
        result.append({**entry,'candidate_regions':describe_regions(data,tuple(entry['image_size']))})
    return result


def _rollback_published_crops(doc: dict, start: int) -> None:
    directory=Path(settings.UPLOAD_DIR).resolve()/'smart_doc'/doc['session_id']
    for index in range(start,doc['image_count']):
        path=directory/f'img_{index}.png'
        if path.is_symlink() or path.resolve().parent!=directory.resolve():
            raise ValueError('invalid derived cleanup path')
        path.unlink(missing_ok=True)
    del doc['image_urls'][start:]
    doc['image_count']=start


async def recognize_document(doc: dict, result: dict, *, timeout: float | None = None) -> dict:
    """仅有独立视觉配置时发送图片；逐题失败回退，整份调用受期限限制。"""
    configured_key = settings.VISION_AI_API_KEY
    key = configured_key.get_secret_value() if hasattr(configured_key,'get_secret_value') else configured_key
    if not key or not doc['image_count']:
        return result
    if not settings.VISION_AI_API_BASE.strip() or not settings.VISION_AI_MODEL.strip():
        raise BadRequestError('视觉AI已填写密钥，请同时配置 VISION_AI_API_BASE 和 VISION_AI_MODEL')
    client = LLMClient(api_key=key, api_base=settings.VISION_AI_API_BASE,
                       model=settings.VISION_AI_MODEL, provider=settings.VISION_AI_PROVIDER)
    updated = deepcopy(result)
    questions = updated['questions']
    eligible = [index for index,q in enumerate(questions) if _references(_fields(q,False))]
    if not eligible:
        return result
    notes = []
    selected = eligible[:settings.VISION_AI_MAX_QUESTIONS]
    if len(selected) < len(eligible):
        notes.append(f'视觉校对达到 {settings.VISION_AI_MAX_QUESTIONS} 题上限，其余题目保留原预览。')
    for index in eligible:
        questions[index]['uncertain'] = True
        questions[index]['vision_status'] = 'fallback'
    timeout = settings.VISION_AI_TOTAL_TIMEOUT_SECONDS if timeout is None else min(timeout,settings.VISION_AI_TOTAL_TIMEOUT_SECONDS)
    if timeout <= 0:
        selected = []
        notes.append('文档识别等待期限已到，视觉阶段未发送请求，保留原预览。')
    semaphore = asyncio.Semaphore(settings.VISION_AI_CONCURRENCY)
    method = (doc.get('extraction') or {}).get('method','')
    prepared = {}

    async def recognize(index: int):
        original = questions[index]
        try:
            async with semaphore:
                indices = sorted(_references(_fields(original,False)))
                images = await asyncio.to_thread(load_images, doc, indices)
                regions = [region for region in (doc.get('extraction') or {}).get('source_regions',[])
                           if region.get('image_index') in indices]
                prompt = ('请只校对下面这一道题，不能合并其他题；图片是真实来源，OCR文字仅供参考。'
                          '完整转录题干、各选项和原卷解析，纠正负号、分数、上下标等。'
                          '保留每个[附图N]标记及图的归属。没有的内容不要补造，不解题、不猜答案，'
                          'answer必须为空字符串，uncertain必须为true。Word原生公式原样保留。'
                          '只输出含一个对象的完整JSON数组。\n来源区域：'
                          +json.dumps(regions,ensure_ascii=False)+'\n原预览：'
                          +json.dumps(original,ensure_ascii=False))
                dimensions=[]
                for label,_,data in images:
                    with Image.open(BytesIO(data)) as request_image:
                        dimensions.append({'image_index':int(re.fullmatch(r'\[附图(\d+)\]',label).group(1)),
                                           'image_size':list(request_image.size)})
                prompt += ('\n附图请求像素尺寸：'+json.dumps(dimensions)+'。若选项是图形，在同一个题目对象中增加 option_images 数组，'
                           '每个元素格式 {"label":"A","image_index":N,"coordinate_space":"pixels",'
                           '"image_size":[宽,高],"bbox":[左,上,右,下]}。坐标必须使用对应附图的实际像素，'
                           '不能使用0到1000归一化坐标；框完整包住该选项图形所有笔画，不包含选项字母、题干或相邻图。'
                           '图形选项文字可写为 A. 等标签，由程序裁出原图。只定位实际存在的图，混合图文保留选项文字。'
                           '普通文字选项或定位无法确定时不输出 option_images。不得在选项重复引用整题原图。')
                candidate_regions=await asyncio.to_thread(_describe_sources,doc,original,dimensions)
                if candidate_regions:
                    prompt += ('\n程序从原图提取的候选区域：'+json.dumps(candidate_regions)+
                               '。若图形可由候选区域完整表示，每个option_images元素增加region_ids数组，'
                               '选择对应图形的全部候选region_id（不选题干、选项字母、页边文字或相邻图）。'
                               'bbox使用这些区域的实际坐标。不要漏掉分离笔画；若有选项使用region_ids，'
                               '同一附图的所有图形选项都必须提供region_ids；不能把同一区域分配到不同选项。')
                raw = await client.chat(prompt,system_prompt=SYSTEM_PROMPT,
                                        images=images,max_tokens=8192,temperature=0,
                                        timeout=settings.VISION_AI_TIMEOUT_SECONDS)
                prepared[index] = await asyncio.to_thread(_graphic_candidate,raw,original,method,doc,images)
        except Exception as exc:
            # 不记录模型原始响应或请求内容；来源失败也保留可审查的原预览。
            logger.warning('视觉校对第 {} 题失败，保留来源预览 ({})',index+1,type(exc).__name__)

    tasks = [asyncio.create_task(recognize(index)) for index in selected]
    try:
        async with asyncio.timeout(max(0,timeout)):
            await asyncio.gather(*tasks)
    except TimeoutError:
        notes.append('视觉校对达到整份文档的等待期限，未完成题目保留原预览。')
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
    publish_start=doc['image_count']
    for index in sorted(prepared):
        candidate,crops = prepared[index]
        publication=asyncio.create_task(asyncio.to_thread(_publish_crops,doc,candidate,crops,method))
        try:
            questions[index] = await asyncio.shield(publication)
        except asyncio.CancelledError:
            # A worker thread cannot be canceled. Wait until it finishes before deleting
            # the files this recognition published; never race cleanup against a writer.
            try:
                await publication
            except Exception as exc:
                logger.warning('取消后裁图写入失败 ({})',type(exc).__name__)
            await asyncio.to_thread(_rollback_published_crops,doc,publish_start)
            raise
        except Exception as exc:
            logger.warning('图形选项第 {} 题保存失败，保留来源预览 ({})',index+1,type(exc).__name__)
    succeeded = sum(q.get('vision_status')=='recognized' for q in questions)
    failed = len(eligible)-succeeded
    if failed:
        notes.append(f'视觉校对有 {failed}/{len(eligible)} 题未完成或未通过完整性检查，已保留原内容。')
    notes.append(f'视觉AI已校对 {succeeded}/{len(eligible)} 题，题目和答案仍需人工核验。')
    updated['extraction'] = {**updated.get('extraction',{}), 'vision':{
        'attempted':len(selected), 'succeeded':succeeded, 'fallback':failed,
        'model':settings.VISION_AI_MODEL, 'review_required':True, 'usage':client.usage_summary,
        'retry_limit':0, 'option_images':sum(len(q.get('option_image_regions',[])) for q in questions)}}
    # Questions are the existing durable snapshot. Store one document-level numeric summary there.
    if questions:
        questions[0]['vision_document_usage'] = client.usage_summary
    updated['mode'] = ('vision_ai' if succeeded==len(questions) else 'vision_mixed' if succeeded else result.get('mode','heuristic'))
    for q in questions:
        q['parse_mode'] = updated['mode']
    prior_warning = result.get('warning','').replace('未配置AI，当前使用规则识别','未配置文字AI，文字阶段使用规则识别')
    updated['warning'] = '；'.join(filter(None,[prior_warning,*notes]))
    return updated
