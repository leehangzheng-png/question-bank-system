"""AI-02 protocol is tested at the common real HTTP transport boundary."""
import json
import asyncio
import math
import httpx
import pytest
from pydantic import ValidationError
from app.config import Settings
from app.services.llm_client import LLMClient, LLMError
from app.services.embedding_service import EmbeddingService
import app.services.embedding_service as module


def transport(monkeypatch, payload, status=200):
    calls = []
    original = httpx.AsyncClient
    def respond(request):
        calls.append(request)
        if isinstance(payload, Exception): raise payload
        return httpx.Response(status, content=payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    return calls


def client(base='https://vectors.invalid/v1'):
    return LLMClient(api_key='isolated-vector-key', api_base=base, model='vector-explicit', provider='openai')


def test_chat_configuration_does_not_enable_or_name_embeddings(monkeypatch):
    monkeypatch.setattr(module, 'settings', Settings(_env_file=None, AI_API_KEY='chat-secret', AI_MODEL='chat-model'))
    assert not EmbeddingService().available


def test_embedding_configuration_is_independent(monkeypatch):
    monkeypatch.setattr(module, 'settings', Settings(_env_file=None, AI_API_KEY='', AI_MODEL='chat-model',
        EMBEDDING_API_KEY='vector-secret', EMBEDDING_API_BASE='https://vectors.invalid/v1',
        EMBEDDING_MODEL='dedicated-vector', EMBEDDING_DIMENSIONS=2))
    service = EmbeddingService()
    assert service.available
    assert service.model_identity[:2] == ('https://vectors.invalid', 'dedicated-vector')
    assert 'vector-secret' not in repr(service.model_identity)


@pytest.mark.parametrize('field,value', [('EMBEDDING_DIMENSIONS', 0), ('EMBEDDING_DIMENSIONS', 4097),
    ('EMBEDDING_DIMENSIONS', True)])
def test_dimension_configuration_has_strict_bounds(field, value):
    with pytest.raises(ValidationError): Settings(_env_file=None, **{field:value})


async def test_response_indices_restore_input_order_and_normalize_v1(monkeypatch):
    calls = transport(monkeypatch, {'data':[{'index':1,'embedding':[0.0,1.0]}, {'index':0,'embedding':[1.0,0.0]}]})
    result = await client().embeddings(['first','second'], dimensions=2, timeout=1)
    assert result == [[1.0,0.0],[0.0,1.0]]
    assert calls[0].url.path == '/v1/embeddings'
    body=json.loads(calls[0].content)
    assert body['model']=='vector-explicit' and body['input']==['first','second']


@pytest.mark.parametrize('data', [None, [], {}, [{'index':0,'embedding':[1.0,0.0]}],
    [{'index':0,'embedding':[1,0]},{'index':0,'embedding':[0,1]}],
    [{'index':1,'embedding':[1,0]},{'index':2,'embedding':[0,1]}],
    [{'index':True,'embedding':[1,0]},{'index':0,'embedding':[0,1]}],
    [{'index':'0','embedding':[1,0]},{'index':1,'embedding':[0,1]}],
    [{'index':0,'embedding':[]},{'index':1,'embedding':[0,1]}],
    [{'index':0,'embedding':[1]},{'index':1,'embedding':[0,1]}],
    [{'index':0,'embedding':[True,0]},{'index':1,'embedding':[0,1]}],
    [{'index':0,'embedding':['1',0]},{'index':1,'embedding':[0,1]}],
    [{'index':0,'embedding':[math.nan,0]},{'index':1,'embedding':[0,1]}],
    [{'index':0,'embedding':[math.inf,0]},{'index':1,'embedding':[0,1]}],
    [{'index':0,'embedding':[0,0]},{'index':1,'embedding':[0,1]}]])
async def test_invalid_protocol_is_redacted_failure(monkeypatch, data):
    transport(monkeypatch, {'data':data,'private':'source-secret'})
    with pytest.raises(LLMError) as error:
        await client().embeddings(['private input','second'], dimensions=2, timeout=1)
    assert 'private' not in str(error.value) and 'secret' not in str(error.value)


@pytest.mark.parametrize('texts', [[], ['a']*65, ['x'*2001], ['x'*1000]*17])
async def test_request_budget_rejects_before_network(monkeypatch, texts):
    calls=transport(monkeypatch, {})
    with pytest.raises(LLMError): await client().embeddings(texts, dimensions=2, timeout=1)
    assert calls==[]


@pytest.mark.parametrize('payload', [b'not JSON', b'['*2000+b'0'+b']'*2000,
    b'{"data":[],"data":[{"index":0,"embedding":[1,0]}]}', b'x'*(4*1024*1024+1)], ids=['json','deep','duplicate-key','oversize'])
async def test_malformed_or_oversized_envelope_fails(monkeypatch, payload):
    transport(monkeypatch,payload)
    with pytest.raises(LLMError): await client().embeddings(['private'], dimensions=2, timeout=1)


@pytest.mark.parametrize('a,b', [([1,0],[1]), ([0,0],[1,0]), ([math.nan,1],[1,0]), ([True,1],[1,0])])
def test_cosine_refuses_incomparable_or_invalid_vectors(a,b):
    with pytest.raises(ValueError): EmbeddingService.cosine_similarity(a,b)

async def test_slow_chunked_response_obeys_total_request_deadline(monkeypatch):
    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(20):
                await asyncio.sleep(0.005)
                yield b' '
            yield b'{"data":[{"index":0,"embedding":[1,0]}]}'
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs: original(
        transport=httpx.MockTransport(lambda request:httpx.Response(200,stream=Slow())),**kwargs))
    with pytest.raises(LLMError): await client().embeddings(['source'],dimensions=2,timeout=0.02)
