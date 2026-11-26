import httpx
import pytest
from app.services.llm_client import LLMClient


@pytest.mark.parametrize('provider',['openai','anthropic','dashscope'])
async def test_usage_summary_counts_real_response_and_never_keeps_private_fields(monkeypatch,provider):
    original=httpx.AsyncClient
    usage={'prompt_tokens':12,'completion_tokens':7,'secret':'must-not-retain'} if provider=='openai' else {
        'input_tokens':12,'output_tokens':7,'secret':'must-not-retain'}
    bodies={'openai':{'choices':[{'message':{'content':'ok'}}]},
            'anthropic':{'content':[{'type':'text','text':'ok'}]},
            'dashscope':{'output':{'choices':[{'message':{'content':[{'text':'ok'}]}}]}}}
    payload={**bodies[provider],'usage':usage}
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(
        transport=httpx.MockTransport(lambda _:httpx.Response(200,json=payload)),**kwargs))
    client=LLMClient(api_key='test',api_base='https://test/v1',model='test',provider=provider)
    assert await client.chat('private-document')=='ok'
    summary=getattr(client,'usage_summary',None)
    assert summary is not None, '公共客户端没有保留实际 token 计数'
    assert summary=={'requests':1,'responses_with_usage':1,'input_tokens':12,'output_tokens':7,'complete':True}


async def test_missing_usage_and_failed_call_are_unknown_with_no_retries(monkeypatch):
    original=httpx.AsyncClient
    count=0
    def handler(_):
        nonlocal count
        count+=1
        return httpx.Response(200,json={'choices':[{'message':{'content':'ok'}}]}) if count==1 else httpx.Response(503)
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))
    client=LLMClient(api_key='test',api_base='https://test/v1',model='test')
    assert await client.chat('a')=='ok'
    with pytest.raises(Exception):await client.chat('b')
    summary=getattr(client,'usage_summary',None)
    assert summary is not None
    assert summary=={'requests':2,'responses_with_usage':0,'input_tokens':None,'output_tokens':None,'complete':False}
    assert count==2
