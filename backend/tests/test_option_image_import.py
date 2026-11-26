"""Graphic options must survive the real recognition/session/save seam."""
import io
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image, ImageDraw
from app.config import settings
from app.api import imports as api
from app.services.document_vision import recognize_document
from app.services.document_fidelity import prepare_document_preview
from app.services.smart_parse_service import SmartParseService, _heuristic_parse
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner
from tests.test_document_recognition_api import preview
from app.models.smart_doc_session import SmartDocSession
from app.models.question import Question
from sqlalchemy import select
from app.exceptions import BadRequestError


def graphic_document(monkeypatch, root):
    sid='8'*32
    directory=root/'smart_doc'/sid
    directory.mkdir(parents=True)
    image=Image.new('RGB',(600,180),'white')
    draw=ImageDraw.Draw(image)
    for x,color in zip((30,170,310,450),('red','green','blue','black')):
        draw.rectangle((x,50,x+95,130),fill=color)
    data=io.BytesIO();image.save(data,format='PNG')
    (directory/'img_0.png').write_bytes(data.getvalue())
    doc={'session_id':sid,'image_count':1,'image_urls':[f'/uploads/smart_doc/{sid}/img_0.png'],
         'text':'【题目1】下列四个图形哪个符合条件？{{img:0}}',
         'extraction':{'method':'local_ocr','question_count':1,'required_image_indices':[0],
                       'question_image_indices':{'1':[0]},'question_types':{'1':1},
                       'source_regions':[{'image_index':0,'number':1,'page':1,'kind':'question'}]}}
    questions=[SmartParseService._to_dict(q,i) for i,q in enumerate(_heuristic_parse(doc['text']))]
    result={'questions':questions,'total_count':1,'mode':'heuristic','warning':''}
    monkeypatch.setattr(api.smart_doc_parser,'parse',lambda *_:doc)
    monkeypatch.setattr(api.smart_parse_service,'parse',AsyncMock(return_value=result))
    monkeypatch.setattr(settings,'VISION_AI_API_KEY','test-key')
    monkeypatch.setattr(settings,'VISION_AI_API_BASE','https://vision.test/v1')
    monkeypatch.setattr(settings,'VISION_AI_MODEL','vision-model')
    monkeypatch.setattr(settings,'VISION_AI_PROVIDER','openai')
    return doc,result,data.getvalue()


def reply():
    return [{'type':1,'difficulty':3,'content':'下列四个图形哪个符合条件？{{img:0}}',
             'options':['A.','B.','C.','D.'],'answer':'','explanation':'','uncertain':True,
             'option_images':[{'label':label,'image_index':0,'coordinate_space':'pixels',
                               'image_size':[600,180],'bbox':[x+8,57,x+80,124]}
                              for label,x in zip('ABCD',(30,170,310,450))]}]


def serve(monkeypatch, item):
    calls=[]
    original=httpx.AsyncClient
    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(item,ensure_ascii=False)}}],
                                       'usage':{'prompt_tokens':100,'completion_tokens':50}})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))
    return calls


async def test_one_request_crops_four_options_and_persists_source_lineage(smart_doc_env,monkeypatch):
    maker,root,_=smart_doc_env
    doc,_,source=graphic_document(monkeypatch,root)
    calls=serve(monkeypatch,reply())
    data=(await preview()).data
    question=data['questions'][0]
    assert question['vision_status']=='recognized', '合法图形选项定位不能退回空选项'
    assert question['options']==['A. {{img:1}}','B. {{img:2}}','C. {{img:3}}','D. {{img:4}}']
    assert '{{img:0}}' not in question['content_full']
    assert '来源核对' in question['explanation'] and '{{img:0}}' in question['explanation']
    assert data['image_count']==5 and len(calls)==1
    assert data['extraction']['vision']['usage']['input_tokens']==100
    directory=root/'smart_doc'/doc['session_id']
    assert (directory/'img_0.png').read_bytes()==source
    for index,color in enumerate(((255,0,0),(0,128,0),(0,0,255),(0,0,0)),1):
        with Image.open(directory/f'img_{index}.png') as crop:
            # Full 96x81 rectangle, plus margin; tight model box cuts both edges.
            assert crop.width>=96 and crop.height>=81
            assert crop.getpixel((crop.width//2,crop.height//2))==color
    assert [r['label'] for r in question['option_image_regions']]==list('ABCD')
    async with maker() as db:
        saved=await db.get(SmartDocSession,doc['session_id'])
        assert saved.image_count==5
        assert saved.questions[0]['options']==question['options']
        assert saved.questions[0]['vision_document_usage']['requests']==1


async def test_confirm_reopen_and_retry_keep_option_pixels_without_another_ai_call(smart_doc_env,monkeypatch):
    maker,root,_=smart_doc_env
    doc,_,_=graphic_document(monkeypatch,root)
    calls=serve(monkeypatch,reply())
    data=(await preview()).data
    body=api.SmartDocConfirmRequest(session_id=doc['session_id'],selected_indices=[1],subject_id=1)
    with pytest.raises(BadRequestError):await api.smart_doc_confirm(body,_owner())
    # Test fixture uses the actual persistent edit/review routes, never mutates source flags.
    from tests.document_review_fixtures import reviewed_doc_body
    body=await reviewed_doc_body(doc['session_id'],answers={1:'A'})
    expected=[(root/'smart_doc'/doc['session_id']/f'img_{i}.png').read_bytes() for i in (1,2,3,4,0)]
    first=await api.smart_doc_confirm(body,_owner())
    again=await api.smart_doc_confirm(body,_owner())
    assert first.data.import_id==again.data.import_id and len(calls)==1
    async with maker() as db:
        question=(await db.execute(select(Question))).scalar_one()
        assert question.options==['A. {{img:0}}','B. {{img:1}}','C. {{img:2}}','D. {{img:3}}']
        assert '来源核对' in question.explanation and '{{img:4}}' in question.explanation
        assert [(root/path).read_bytes() for path in question.images]==expected


async def test_exclusive_crop_write_failure_leaves_no_partial_group(smart_doc_env,monkeypatch):
    from pathlib import Path
    _,root,_=smart_doc_env
    doc,result,_=graphic_document(monkeypatch,root)
    serve(monkeypatch,reply())
    # A collision on the second crop must preserve that unrelated file and roll back the first.
    collision=root/'smart_doc'/doc['session_id']/'img_2.png'
    collision.write_bytes(b'existing-file')
    updated=await recognize_document(doc,prepare_document_preview(doc,result))
    assert updated['questions'][0]['vision_status']=='fallback'
    assert doc['image_count']==1
    assert not collision.with_name('img_1.png').exists()
    assert collision.read_bytes()==b'existing-file'


async def test_reverse_network_completion_keeps_question_and_crop_number_order(smart_doc_env,monkeypatch):
    import asyncio
    from copy import deepcopy
    _,root,_=smart_doc_env
    doc,result,source=graphic_document(monkeypatch,root)
    directory=root/'smart_doc'/doc['session_id'];(directory/'img_1.png').write_bytes(source)
    doc['image_urls'].append(doc['image_urls'][0].replace('img_0','img_1'));doc['image_count']=2
    result=prepare_document_preview(doc | {'image_count':1},result)
    second=deepcopy(result['questions'][0]);second['index']=2
    second['content_full']=second['content_full'].replace('{{img:0}}','{{img:1}}')
    second['source_regions']=[{'image_index':1,'number':2,'kind':'question'}]
    result['questions'].append(second);result['total_count']=2
    original=httpx.AsyncClient;completed=[]
    async def handler(request):
        content=json.loads(request.content)['messages'][-1]['content']
        number=0 if any(part.get('text')=='[附图0]' for part in content) else 1
        if number==0:await asyncio.sleep(.05)
        completed.append(number)
        item=reply();item[0]['content']=item[0]['content'].replace('{{img:0}}',f'{{{{img:{number}}}}}')
        for loc in item[0]['option_images']:loc['image_index']=number
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(item,ensure_ascii=False)}}]})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))
    updated=await recognize_document(doc,result)
    assert completed==[1,0]
    assert updated['questions'][0]['options']==[f'{c}. {{{{img:{i}}}}}' for i,c in enumerate('ABCD',2)]
    assert updated['questions'][1]['options']==[f'{c}. {{{{img:{i}}}}}' for i,c in enumerate('ABCD',6)]
    assert doc['image_count']==10


async def test_total_deadline_during_crop_calculation_does_not_publish_late_files(smart_doc_env,monkeypatch):
    import time
    import asyncio
    import app.services.document_vision as vision
    _,root,_=smart_doc_env
    doc,result,_=graphic_document(monkeypatch,root);serve(monkeypatch,reply())
    original=vision._graphic_candidate
    def slow(*args):
        time.sleep(.05)
        return original(*args)
    monkeypatch.setattr(vision,'_graphic_candidate',slow)
    updated=await recognize_document(doc,prepare_document_preview(doc,result),timeout=.01)
    await asyncio.sleep(.12)
    assert updated['questions'][0]['vision_status']=='fallback'
    assert doc['image_count']==1
    assert sorted(p.name for p in (root/'smart_doc'/doc['session_id']).iterdir())==['img_0.png']


async def test_cancel_during_publication_waits_and_rolls_back_only_derived_files(smart_doc_env,monkeypatch):
    import time
    import asyncio
    import threading
    import app.services.document_vision as vision
    _,root,_=smart_doc_env
    doc,result,_=graphic_document(monkeypatch,root);serve(monkeypatch,reply())
    entered=threading.Event();original=vision._publish_crops
    def slow(*args):
        entered.set();time.sleep(.04)
        return original(*args)
    monkeypatch.setattr(vision,'_publish_crops',slow)
    task=asyncio.create_task(recognize_document(doc,prepare_document_preview(doc,result)))
    while not entered.is_set():await asyncio.sleep(.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    await asyncio.sleep(.08)
    assert doc['image_count']==1
    assert len(doc['image_urls'])==1
    assert sorted(p.name for p in (root/'smart_doc'/doc['session_id']).iterdir())==['img_0.png']


async def test_scan_uses_ocr_image_budget_when_source_already_exceeds_native_word_limit(smart_doc_env,monkeypatch):
    _,root,_=smart_doc_env
    doc,result,source=graphic_document(monkeypatch,root);serve(monkeypatch,reply())
    original=prepare_document_preview(doc,result)
    directory=root/'smart_doc'/doc['session_id']
    for index in range(1,42):
        (directory/f'img_{index}.png').write_bytes(source)
        doc['image_urls'].append(f'/uploads/smart_doc/{doc["session_id"]}/img_{index}.png')
    doc['image_count']=42
    monkeypatch.setattr(settings,'SMART_DOC_MAX_IMAGES',20)
    monkeypatch.setattr(settings,'SMART_DOC_OCR_MAX_REGIONS',80)
    updated=await recognize_document(doc,original)
    assert updated['questions'][0]['vision_status']=='recognized'
    assert doc['image_count']==46


@pytest.mark.parametrize('damage',['foreign','unit','overlap','missing','duplicate','outside'])
async def test_invalid_graphic_group_preserves_original_and_creates_no_crops(smart_doc_env,monkeypatch,damage):
    _,root,_=smart_doc_env
    doc,result,source=graphic_document(monkeypatch,root)
    item=reply(); loc=item[0]['option_images']
    if damage=='foreign':loc[0]['image_index']=99
    if damage=='unit':loc[0]['coordinate_space']='normalized'
    if damage=='overlap':loc[1]['bbox']=loc[0]['bbox']
    if damage=='missing':loc.pop()
    if damage=='duplicate':loc[1]['label']='A'
    if damage=='outside':loc[0]['bbox'][2]=601
    serve(monkeypatch,item)
    updated=await recognize_document(doc,prepare_document_preview(doc,result))
    assert updated['questions'][0]['vision_status']=='fallback'
    assert doc['image_count']==1
    directory=root/'smart_doc'/doc['session_id']
    assert sorted(p.name for p in directory.iterdir())==['img_0.png']
    assert (directory/'img_0.png').read_bytes()==source
