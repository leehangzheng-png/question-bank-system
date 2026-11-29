"""导入实际视觉请求、逐题图归属、待审核门禁及安全回退。"""
import base64
import importlib
import importlib.util
import io
import json
from pathlib import Path
import asyncio
import httpx
import pytest
from PIL import Image
from app.config import settings
from app.api import imports as api
from app.services.document_fidelity import prepare_document_preview
from app.services.smart_parse_service import SmartParseService, _heuristic_parse
from app.models.smart_doc_session import SmartDocSession
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner
from tests.test_document_recognition_api import setup_document, preview
from tests.image_fixtures import make_image


def module():
    assert importlib.util.find_spec('app.services.document_vision') is not None, '文档导入缺少实际视觉 AI 调用'
    return importlib.import_module('app.services.document_vision')


def configure(monkeypatch):
    monkeypatch.setattr(settings,'VISION_AI_API_KEY','vision-test-key')
    monkeypatch.setattr(settings,'VISION_AI_API_BASE','https://vision.test/v1')
    monkeypatch.setattr(settings,'VISION_AI_MODEL','vision-model')
    monkeypatch.setattr(settings,'VISION_AI_PROVIDER','openai')


def transport(monkeypatch,handler):
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))


def visual_reply(number=1):
    return [{'type':5,'difficulty':3,'content':
             '求 $x^2$ 与 $\\frac{1}{2}$ {{img:0}}' if number==1 else '第二题 {{img:2}}',
             'options':None,'answer':'','explanation':'原图解析 {{img:1}}' if number==1 else '',
             'uncertain':False}]


def response(reply):
    return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(reply,ensure_ascii=False)}}]})


@pytest.mark.parametrize('provider',['openai','dashscope'])
async def test_import_reaches_real_visual_client_and_persists_corrections(smart_doc_env,monkeypatch,provider):
    module()
    configure(monkeypatch)
    monkeypatch.setattr(settings,'VISION_AI_PROVIDER',provider)
    maker,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    doc['text']=doc['text'].replace('第一题','求x2')
    seen=[]
    def server(request):
        payload=json.loads(request.content)
        content=(payload['input'] if provider=='dashscope' else payload)['messages'][-1]['content']
        labels=[b['text'] for b in content if 'text' in b][:-1]
        seen.append(labels)
        for block in content:
            url=block.get('image') or block.get('image_url',{}).get('url')
            if url:
                with Image.open(io.BytesIO(base64.b64decode(url.split(',',1)[1]))) as image:
                    image.load()
        reply=visual_reply(1 if '[附图0]' in labels else 2)
        if provider=='dashscope':
            return httpx.Response(200,json={'output':{'choices':[{'message':{'content':[
                {'text':json.dumps(reply,ensure_ascii=False)}]}}]}})
        return response(reply)
    transport(monkeypatch,server)
    data=(await preview()).data
    assert data['mode']=='vision_ai'
    assert sorted(seen)==[['[附图0]','[附图1]'],['[附图2]']]
    assert '$x^2$' in data['questions'][0]['content_full']
    assert all(q['uncertain'] for q in data['questions'])
    assert data['questions'][0]['image_urls']==doc['image_urls'][:2]
    assert data['extraction']['vision']['succeeded']==2
    async with maker() as db:
        saved=await db.get(SmartDocSession,doc['session_id'])
        assert '$x^2$' in saved.questions[0]['content_full']
        assert saved.questions[0]['vision_status']=='recognized'


@pytest.mark.parametrize('damage',['missing_image','wrong_image','missing_formula','empty','multiple','bad_options','guess'])
async def test_invalid_visual_question_keeps_original_source(smart_doc_env,monkeypatch,damage):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root,ocr=False)
    result=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    reply=visual_reply()
    if damage=='missing_image': reply[0]['explanation']=''
    if damage=='wrong_image': reply[0]['explanation']='{{img:2}}'
    if damage=='missing_formula': reply[0]['content']='改变后缺少源公式 {{img:0}}'
    if damage=='empty': reply=[]
    if damage=='multiple': reply*=2
    if damage=='bad_options': reply[0]['options']='A. 假选项'
    if damage=='guess': reply[0]['answer']='AI猜的答案'
    transport(monkeypatch,lambda request:response(reply))
    updated=await vision.recognize_document(doc,result)
    assert updated['questions'][0]['content_full']==result['questions'][0]['content_full']
    assert updated['questions'][0]['vision_status']=='fallback'
    assert updated['questions'][0]['uncertain']
    assert updated['extraction']['vision']['succeeded']==0
    assert '视觉' in updated['warning']


async def test_one_visual_failure_does_not_discard_other_correction(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    def server(request):
        blocks=json.loads(request.content)['messages'][-1]['content']
        return response(visual_reply()) if any(b.get('text')=='[附图0]' for b in blocks) else httpx.Response(503,text='private-document')
    transport(monkeypatch,server)
    result=await vision.recognize_document(doc,original)
    assert result['mode']=='vision_mixed'
    assert '$x^2$' in result['questions'][0]['content_full']
    assert result['questions'][1]['content_full']==original['questions'][1]['content_full']
    assert 'private-document' not in result['warning']
    assert result['extraction']['vision']['succeeded']==1


async def test_total_deadline_cancels_pending_requests(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    monkeypatch.setattr(settings,'VISION_AI_TOTAL_TIMEOUT_SECONDS',0.02)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    async def server(request):
        await asyncio.sleep(5)
        return response(visual_reply())
    transport(monkeypatch,server)
    result=await asyncio.wait_for(vision.recognize_document(doc,original),1)
    assert result['extraction']['vision']['succeeded']==0
    assert all(q['vision_status']=='fallback' for q in result['questions'])


async def test_missing_key_keeps_existing_import_without_network(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    monkeypatch.setattr(settings,'VISION_AI_API_KEY','')
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    result=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    transport(monkeypatch,lambda request:pytest.fail('no vision key means no request'))
    assert await vision.recognize_document(doc,result)==result


async def test_cross_session_image_url_is_never_read_or_sent(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    result=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    doc['image_urls'][0]='/uploads/smart_doc/'+'b'*32+'/img_0.png'
    transport(monkeypatch,lambda request:response(visual_reply(2)))
    updated=await vision.recognize_document(doc,result)
    assert updated['questions'][0]['vision_status']=='fallback'
    assert updated['extraction']['vision']['succeeded']==1


async def test_image_resize_preserves_saved_original_and_alpha(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    original=root/'smart_doc'/doc['session_id']/'img_0.png'
    stream=io.BytesIO()
    Image.new('RGBA',(2600,300),(0,0,0,0)).save(stream,format='PNG')
    original.write_bytes(stream.getvalue())
    encoded=vision.load_images(doc,[0])[0][2]
    with Image.open(io.BytesIO(encoded)) as image:
        assert max(image.size)<=2000
        assert image.convert('RGB').getpixel((0,0))==(255,255,255)
    assert original.read_bytes()==stream.getvalue()


async def test_visual_image_budget_does_not_silently_send_partial_question(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    monkeypatch.setattr(settings,'VISION_AI_MAX_QUESTIONS',1)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    result=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    transport(monkeypatch,lambda request:response(visual_reply()))
    updated=await vision.recognize_document(doc,result)
    assert updated['extraction']['vision']['succeeded']==1
    assert updated['questions'][1]['vision_status']=='fallback'
    assert '上限' in updated['warning']


async def test_visual_corrects_existing_ocr_formula_without_losing_source_image(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    result=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    result['questions'][0]['content_full']='OCR错误公式 $x^3$ {{img:0}}'
    transport(monkeypatch,lambda request:response(visual_reply()))
    updated=await vision.recognize_document(doc,result)
    assert '$x^2$' in updated['questions'][0]['content_full']
    assert updated['questions'][0]['vision_status']=='recognized'
    assert '$x^3$' in updated['questions'][0]['vision_original_content']


async def test_native_formula_cannot_move_between_options(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root,ocr=False)
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    original['questions'][0].update(type=1,options=['A. $x^2$','B. $x^3$'],answer='A')
    reply=visual_reply()
    reply[0].update(type=1,options=['A. $x^3$','B. $x^2$'])
    transport(monkeypatch,lambda request:response(reply))
    updated=await vision.recognize_document(doc,original)
    assert updated['questions'][0]['vision_status']=='fallback'
    assert updated['questions'][0]['options']==['A. $x^2$','B. $x^3$']
    assert updated['questions'][0]['answer']=='A'


async def test_document_text_and_vision_share_one_deadline(smart_doc_env,monkeypatch):
    module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    # 整份期限已有剩余预算约束时，三块文字请求不能再无限追加视觉等待。
    from app.services import document_vision
    original_parse=api.smart_parse_service.parse
    async def slow_parse(text):
        await asyncio.sleep(0.12)
        return await original_parse(text)
    monkeypatch.setattr(api.smart_parse_service,'parse',slow_parse)
    # 用真正的时间缩放重放：文本需0.12s、视觉需0.12s，总预算0.16s。
    if hasattr(settings,'SMART_DOC_RECOGNITION_TIMEOUT_SECONDS'):
        monkeypatch.setattr(settings,'SMART_DOC_RECOGNITION_TIMEOUT_SECONDS',0.16)
    else:
        monkeypatch.setattr(type(settings),'SMART_DOC_RECOGNITION_TIMEOUT_SECONDS',0.16,raising=False)
    async def server(request):
        await asyncio.sleep(0.12)
        return response(visual_reply())
    transport(monkeypatch,server)
    # 断言"交给视觉的预算"，而不是墙上耗时：0.12s 的文字之后，视觉只应拿到
    # 这 0.16s 期限的剩余，绝不能重新计满。计时断言在 runner 上只剩几十毫秒
    # 余量，机器一抖动就误报，也说不清是哪个环节超了。
    budgets=[]
    real_recognize=document_vision.recognize_document
    async def spying_recognize(doc,result,*,timeout=None):
        budgets.append(timeout)
        return await real_recognize(doc,result,timeout=timeout)
    monkeypatch.setattr(document_vision,'recognize_document',spying_recognize)
    start=asyncio.get_running_loop().time()
    data=(await preview()).data
    assert asyncio.get_running_loop().time()-start < 1.0
    assert budgets, '前提：视觉分支确实被调用'
    # 上界取 0.12s：整份期限 0.16s，文字阶段最多占 40%（imports.py 的 text_timeout
    # 拆分），视觉拿到的必然小于这个上界；重新计满 0.16s 才会越过它。
    assert budgets[0] is not None and budgets[0] <= 0.12, (
        f'视觉只应拿整份期限的剩余预算，实际 {budgets[0]}')
    assert data['extraction']['vision']['succeeded']==0
    assert all(q['vision_status']=='fallback' for q in data['questions'])
    assert data['questions'][0]['image_urls']==doc['image_urls'][:2]


async def test_scan_transcription_keeps_program_owned_source_anchors(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    reply=visual_reply()
    reply[0]['content']='求 $x^2$ 与 $\\frac{1}{2}$'
    reply[0]['explanation']='原图解析'
    transport(monkeypatch,lambda request:response(reply))
    updated=await vision.recognize_document(doc,original)
    assert updated['questions'][0]['vision_status']=='recognized'
    assert '$x^2$' in updated['questions'][0]['content_full']
    assert '{{img:0}}' in updated['questions'][0]['content_full']
    assert '{{img:1}}' in updated['questions'][0]['explanation']
    from app.services.document_fidelity import _fields, _references
    assert _references(_fields(updated['questions'][0],False))=={0,1}


async def test_scan_source_anchor_cannot_move_to_another_field(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    reply=visual_reply()
    reply[0]['content']='求 $x^2$ {{img:1}}'
    reply[0]['explanation']='原图解析 {{img:0}}'
    transport(monkeypatch,lambda request:response(reply))
    updated=await vision.recognize_document(doc,original)
    assert updated['questions'][0]['vision_status']=='fallback'
    assert updated['questions'][0]['content_full']==original['questions'][0]['content_full']


async def test_scan_region_roles_override_ocr_diagram_letters_as_options(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    doc['extraction']['source_regions'].append({'image_index':1,'number':1,'page':2,'kind':'explanation'})
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    original['questions'][0]['content_full']='求证三角形全等 $\\frac{1}{2}$'
    original['questions'][0]['options']=['F. {{img:0}}']
    transport(monkeypatch,lambda request:response(visual_reply()))
    updated=await vision.recognize_document(doc,original)
    assert updated['questions'][0]['vision_status']=='recognized'
    assert '{{img:0}}' in updated['questions'][0]['content_full']
    assert updated['questions'][0]['options'] is None
    assert '{{img:1}}' in updated['questions'][0]['explanation']


async def test_scan_cannot_duplicate_whole_question_crop_as_option_images(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    doc['extraction']['source_regions'].append({'image_index':1,'number':1,'page':2,'kind':'explanation'})
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    reply=visual_reply()
    reply[0].update(type=1,options=['A. {{img:0}}','B. {{img:0}}','C. {{img:0}}','D. {{img:0}}'])
    transport(monkeypatch,lambda request:response(reply))
    updated=await vision.recognize_document(doc,original)
    assert updated['questions'][0]['vision_status']=='fallback'


async def test_label_only_image_options_are_not_reported_as_complete(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    reply=visual_reply()
    reply[0].update(type=1,options=['A.','B.','C.','D.'])
    transport(monkeypatch,lambda request:response(reply))
    updated=await vision.recognize_document(doc,original)
    assert updated['questions'][0]['vision_status']=='fallback'
    assert updated['questions'][0]['content_full']==original['questions'][0]['content_full']


async def test_single_letter_mathematical_options_remain_valid(smart_doc_env,monkeypatch):
    vision=module()
    configure(monkeypatch)
    _,root,_=smart_doc_env
    doc=setup_document(monkeypatch,root)
    original=prepare_document_preview(doc,api.smart_parse_service.parse.return_value)
    reply=visual_reply()
    reply[0].update(type=1,options=['x','y'])
    transport(monkeypatch,lambda request:response(reply))
    updated=await vision.recognize_document(doc,original)
    assert updated['questions'][0]['vision_status']=='recognized'
    assert updated['questions'][0]['options']==['x','y']


@pytest.mark.parametrize('qtype', [4, 5])
@pytest.mark.parametrize('ocr', [False, True])
async def test_visual_correction_retains_source_answer_formulas(smart_doc_env, monkeypatch, qtype, ocr):
    vision = module()
    configure(monkeypatch)
    _, root, _ = smart_doc_env
    doc = setup_document(monkeypatch, root, ocr=ocr)
    original = prepare_document_preview(doc, api.smart_parse_service.parse.return_value)
    original['questions'][0].update(type=qtype, answer=r'$\frac{7}{3}$\n$x^4$')
    reply = visual_reply()
    reply[0]['type'] = qtype
    if not ocr:
        # Native literals are authoritative; visual additions belong beside
        # their source image instead of replacing the existing plain stem.
        reply[0]['content'] = original['questions'][0]['content_full'].replace(
            '{{img:0}}', ' 补充 $x^2$ {{img:0}}')
    transport(monkeypatch, lambda request: response(reply))

    updated = await vision.recognize_document(doc, original)

    assert updated['questions'][0]['vision_status'] == 'recognized'
    assert updated['questions'][0]['answer'] == original['questions'][0]['answer']
    assert updated['questions'][0]['uncertain'] is True
    assert original['questions'][0]['answer'] == r'$\frac{7}{3}$\n$x^4$'


async def test_source_answer_formula_cannot_hide_formula_moved_out_of_stem(smart_doc_env, monkeypatch):
    vision = module()
    configure(monkeypatch)
    _, root, _ = smart_doc_env
    doc = setup_document(monkeypatch, root, ocr=False)
    original = prepare_document_preview(doc, api.smart_parse_service.parse.return_value)
    original['questions'][0]['answer'] = r'$\frac{1}{2}$'
    reply = visual_reply()
    reply[0]['content'] = '第一道题保留图片但是删除原生公式 {{img:0}}'
    reply[0]['explanation'] = r'原图解析 $\frac{1}{2}$ {{img:1}}'
    transport(monkeypatch, lambda request: response(reply))

    updated = await vision.recognize_document(doc, original)

    assert updated['questions'][0]['vision_status'] == 'fallback'
    assert updated['questions'][0]['content_full'] == original['questions'][0]['content_full']
    assert updated['questions'][0]['answer'] == original['questions'][0]['answer']
