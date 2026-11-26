"""Real detached HTTP/SQLite candidate scan; only provider transport is fake."""
import asyncio
import json
from pathlib import Path
import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import insert, select, update
from app.api import semantic_search as api
from app.config import settings
from app.models.question import Question
from app.services.embedding_service import EmbeddingService
from tests.test_ai_analysis_contract import ai_db


@pytest.fixture
def vectors(ai_db, monkeypatch, tmp_path):
    client,maker,ids,active=ai_db
    monkeypatch.setattr(settings,'EMBEDDING_API_KEY',SecretStr('isolated-vector-key'))
    monkeypatch.setattr(settings,'EMBEDDING_API_BASE','https://vectors.invalid/v1')
    monkeypatch.setattr(settings,'EMBEDDING_MODEL','fixture-vector')
    monkeypatch.setattr(settings,'EMBEDDING_DIMENSIONS',2)
    monkeypatch.setattr(settings,'SQLITE_PATH',str(tmp_path/'source.db'))
    service=EmbeddingService()
    monkeypatch.setattr(api,'embedding_service',service)
    monkeypatch.setattr(api,'async_session_factory',maker,raising=False)
    calls=[]; state={}
    original=httpx.AsyncClient
    async def respond(request):
        body=json.loads(request.content);calls.append(body)
        assert not active,'remote inference must hold no authentication/input transaction'
        if state.get('gate') and (not state.get('pause_on') or state['pause_on'] in body['input']):
            state['entered'].set();await state['gate'].wait()
        if state.get('fail'):return httpx.Response(503,json={'private':'hidden'})
        return httpx.Response(200,json={'data':[{'index':i,'embedding':state.get('values',{}).get(text,state.get('default_vector',[1.0,0.0]))}
            for i,text in enumerate(body['input'])]})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(respond),**kwargs))
    return client,maker,ids,service,calls,state


async def search(client,query='needle',**filters):
    return await client.post('/api/semantic-search/',json={'query':query,'top_k':100,**filters})


async def add_many(maker,subject,count):
    from datetime import datetime
    async with maker() as db:
        await db.execute(insert(Question),[{'type':3,'subject_id':subject,'content':f'filler {i}', 'answer':False,
            'answer_status':'confirmed','difficulty':3} for i in range(count)])
        await db.execute(update(Question).where(Question.id==1).values(content='needle ancient',updated_at=datetime(2000,1,1)))
        await db.commit()


async def test_old_question_beyond_latest_5000_is_included(vectors,monkeypatch):
    client,maker,ids,service,calls,state=vectors
    service._api_key=''
    await add_many(maker,ids['subject'],5001)
    response=await search(client)
    assert response.status_code==200,response.text
    assert [row['question_id'] for row in response.json()['data']]==[1]
    assert calls==[]


async def test_restart_and_large_corpus_warming_has_bounded_calls(vectors,monkeypatch):
    client,maker,ids,service,calls,state=vectors
    await add_many(maker,ids['subject'],5001)
    state.update(default_vector=[0,1],values={'needle':[1,0],'needle ancient 错误':[1,0]})
    for attempt in range(40):
        before=len(calls)
        response=await search(client)
        assert response.status_code==200,response.text
        assert len(calls)-before<=3
        if response.json()['msg']=='语义向量搜索':break
    else:pytest.fail('persistent warming never completed')
    assert len(calls)>3
    assert [row['question_id'] for row in response.json()['data']]==[1]
    count=len(calls)
    monkeypatch.setattr(api,'embedding_service',EmbeddingService())
    restarted=await search(client)
    assert restarted.status_code==200 and restarted.json()['msg']=='语义向量搜索',restarted.text
    assert len(calls)==count,'warm query and corpus must survive a service restart'
    assert [row['question_id'] for row in restarted.json()['data']]==[1]


async def test_detached_inference_and_one_scale_failure(vectors):
    client,maker,ids,service,calls,state=vectors
    async with maker() as db:
        await db.execute(update(Question).values(content='needle match'));await db.commit()
    state['fail']=True
    response=await search(client)
    assert response.status_code==200,response.text
    assert {row['score'] for row in response.json()['data']}=={1.0}
    assert len(calls)==1
    await search(client)
    assert len(calls)==1,'provider failure must share a cooldown'


async def test_parallel_cold_searches_have_one_provider_owner(vectors):
    client,maker,ids,service,calls,state=vectors
    state.update(gate=asyncio.Event(),entered=asyncio.Event())
    first=asyncio.create_task(search(client))
    try:
        await asyncio.wait_for(state['entered'].wait(),2)
        second=await asyncio.wait_for(search(client),2)
        assert second.status_code==200,second.text
        assert len(calls)==1
    finally:
        state['gate'].set()
        response=await first
    assert response.status_code==200,response.text


async def test_changed_question_and_model_never_reuse_old_persisted_vectors(vectors,monkeypatch):
    client,maker,ids,service,calls,state=vectors
    async with maker() as db:
        await db.execute(update(Question).values(content='before'));await db.commit()
    assert (await search(client)).status_code==200
    state['values']={'after 错误':[0.0,1.0]}
    async with maker() as db:
        await db.execute(update(Question).values(content='after'));await db.commit()
    response=await search(client)
    assert response.status_code==200,response.text
    assert response.json()['data']==[]
    previous=len(calls)
    monkeypatch.setattr(settings,'EMBEDDING_MODEL','other-vector')
    assert (await search(client)).status_code==200
    assert len(calls)>previous


async def test_scan_limit_is_explicit_not_partial(vectors,monkeypatch):
    import app.services.semantic_search_service as module
    client,maker,ids,service,calls,state=vectors
    monkeypatch.setattr(module,'MAX_QUESTIONS',1)
    service._api_key=''
    response=await search(client)
    assert response.status_code==503,response.text
    assert response.json()['data'] is None


async def test_large_text_is_not_truncated_or_silently_omitted(vectors):
    client,maker,ids,service,calls,state=vectors
    async with maker() as db:
        await db.execute(update(Question).where(Question.id==1).values(content='x'*2500+' needle'))
        await db.commit()
    response=await search(client)
    assert response.status_code==200,response.text
    assert [row['question_id'] for row in response.json()['data']]==[1]
    assert '预算' in response.json()['msg']
    assert all(len(text)<=2000 for call in calls for text in call['input'])


async def test_long_batches_obey_count_and_character_budgets(vectors):
    client,maker,ids,service,calls,state=vectors
    await add_many(maker,ids['subject'],100)
    async with maker() as db:
        await db.execute(update(Question).values(content='needle '+'x'*1900));await db.commit()
    response=await search(client)
    assert response.status_code==200,response.text
    assert len(calls)<=3
    assert all(len(call['input'])<=64 and sum(map(len,call['input']))<=16000 for call in calls)
    assert {row['score'] for row in response.json()['data']}=={1.0}


@pytest.mark.parametrize('boundary',['inference','search','bytes'])
async def test_time_and_scan_byte_limits_are_explicit(vectors,monkeypatch,boundary):
    from app.services import semantic_search_service as module
    client,maker,ids,service,calls,state=vectors
    if boundary=='bytes':
        monkeypatch.setattr(module,'MAX_SCAN_BYTES',1);service._api_key=''
    else:
        monkeypatch.setattr(module,'INFERENCE_SECONDS' if boundary=='inference' else 'SEARCH_SECONDS',0.01)
        state.update(gate=asyncio.Event(),entered=asyncio.Event())
    response=await search(client)
    assert response.status_code==(200 if boundary=='inference' else 503),response.text
    assert len(calls)<=1


async def test_candidate_result_arriving_after_edit_does_not_publish(vectors):
    client,maker,ids,service,calls,state=vectors
    async with maker() as db:
        await db.execute(update(Question).values(content='before'));await db.commit()
    state.update(gate=asyncio.Event(),entered=asyncio.Event(),pause_on='before 错误')
    task=asyncio.create_task(search(client))
    try:
        await asyncio.wait_for(state['entered'].wait(),2)
        async with maker() as db:
            await db.execute(update(Question).values(content='after'));await db.commit()
        service.invalidate_question(1)
    finally:
        state['gate'].set()
        response=await task
    assert response.status_code==200,response.text
    assert response.json()['msg'].startswith('关键词搜索')
    state['values']={'after 错误':[0,1]}
    assert (await search(client)).json()['data']==[]


@pytest.mark.parametrize('field,value',[('subject_id',2**63),('subject_id',True),('type','3'),('top_k',True),('query','  '),('unknown',1)])
async def test_strict_public_input_precedes_inference(vectors,field,value):
    client,maker,ids,service,calls,state=vectors
    response=await client.post('/api/semantic-search/',json={'query':'needle',field:value})
    assert response.status_code==422,response.text
    assert calls==[]

async def test_empty_candidates_do_not_spend_remote_budget(vectors):
    from sqlalchemy import delete
    client,maker,ids,service,calls,state=vectors
    async with maker() as db:
        await db.execute(delete(Question));await db.commit()
    response=await search(client)
    assert response.status_code==200 and response.json()['data']==[],response.text
    assert calls==[]

async def test_high_dimension_legal_responses_can_finish_warming(vectors,monkeypatch):
    client,maker,ids,service,calls,state=vectors
    monkeypatch.setattr(settings,'EMBEDDING_DIMENSIONS',4096)
    state['default_vector']=[0.12345678901234568]*4096
    await add_many(maker,ids['subject'],70)
    for _ in range(4):
        previous=len(calls)
        response=await search(client)
        assert response.status_code==200,response.text
        assert len(calls)-previous<=3
        if response.json()['msg']=='语义向量搜索':break
    else:pytest.fail('valid high-dimensional corpus can never finish warming')
    assert all(len(call['input'])<=32 for call in calls)
