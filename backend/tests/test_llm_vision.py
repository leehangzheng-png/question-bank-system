"""真实公共客户端经模拟 HTTP 验证图片字节、端点、密钥隔离与失败脱敏。"""
import base64
import json
import httpx
import pytest
from app.config import settings
from app.services.llm_client import LLMClient, LLMError
from tests.image_fixtures import make_image


def wire(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(
        transport=httpx.MockTransport(handler), **kwargs))


@pytest.mark.parametrize('provider,base,path', [
    ('openai','https://vision.test','/v1/chat/completions'),
    ('openai','https://vision.test/v1/','/v1/chat/completions'),
    ('openai','https://vision.test/compatible-mode/v1','/compatible-mode/v1/chat/completions'),
    ('anthropic','https://vision.test','/v1/messages'),
    ('anthropic','https://vision.test/v1','/v1/messages'),
])
async def test_vision_sends_real_bytes_with_dedicated_credentials(monkeypatch,provider,base,path):
    png = make_image()
    def server(request):
        assert request.url.path == path
        assert 'text-only-key' not in str(request.headers)
        payload = json.loads(request.content)
        assert payload['model'] == 'vision-test-model'
        blocks = payload['messages'][-1]['content']
        assert any(block.get('text') == '[附图7]' for block in blocks)
        if provider == 'openai':
            assert request.headers['authorization'] == 'Bearer vision-test-key'
            url = next(b['image_url']['url'] for b in blocks if b['type']=='image_url')
            assert url.startswith('data:image/png;base64,')
            encoded = url.split(',',1)[1]
            result = {'choices':[{'message':{'content':'公式是 $x^2$'}}]}
        else:
            assert request.headers['x-api-key']=='vision-test-key'
            source = next(b['source'] for b in blocks if b['type']=='image')
            assert source['media_type']=='image/png'
            encoded = source['data']
            result = {'content':[{'type':'thinking','thinking':'internal'},
                                 {'type':'text','text':'公式是 $x^2$'}]}
        assert base64.b64decode(encoded) == png
        return httpx.Response(200,json=result)
    monkeypatch.setattr(settings,'AI_API_KEY','text-only-key')
    wire(monkeypatch,server)
    client = LLMClient(api_key='vision-test-key',api_base=base,model='vision-test-model',provider=provider)
    assert await client.chat('校对公式',images=[('[附图7]','image/png',png)]) == '公式是 $x^2$'


async def test_text_call_preserves_string_message(monkeypatch):
    def server(request):
        assert json.loads(request.content)['messages'][-1]['content']=='原文字请求'
        return httpx.Response(200,json={'choices':[{'message':{'content':'ok'}}]})
    wire(monkeypatch,server)
    assert await LLMClient().chat('原文字请求')=='ok'


@pytest.mark.parametrize('response',[
    httpx.Response(401,text='secret-key-and-document-content'),
    httpx.Response(200,json={'choices':[{'message':{'content':None}}]}),
    httpx.Response(200,json={'choices':[{'message':{'content':''}}]}),
])
async def test_bad_upstream_never_exposes_body(monkeypatch,response):
    wire(monkeypatch,lambda request: response)
    with pytest.raises(LLMError) as raised:
        await LLMClient().chat('private document')
    assert 'secret-key-and-document-content' not in str(raised.value)


async def test_transport_error_is_redacted(monkeypatch):
    def server(request):
        raise httpx.ConnectError('secret-key-in-transport-error',request=request)
    wire(monkeypatch,server)
    with pytest.raises(LLMError) as raised:
        await LLMClient().chat('private document')
    assert 'secret-key-in-transport-error' not in str(raised.value)


@pytest.mark.parametrize('images',[
    [('[附图0]','image/svg+xml',b'<svg/>')],
    [('[附图0]','image/png',b'')],
    [('[附图0]','image/png',b'x'*(2*1024*1024+1))],
    [('[附图0]','image/png',b'x')]*9,
])
async def test_invalid_vision_payload_rejected_before_network(monkeypatch,images):
    def server(request):
        pytest.fail('invalid images must never be sent')
    wire(monkeypatch,server)
    with pytest.raises(LLMError):
        await LLMClient().chat('图片',images=images)


@pytest.mark.parametrize('base',[
    'https://maas.qianwenaiapi.com/api/v1',
    'https://maas.qianwenaiapi.com/api/v1/services/aigc/multimodal-generation/generation',
])
async def test_dashscope_native_multimodal_contract(monkeypatch,base):
    png=make_image()
    def server(request):
        assert request.url.path=='/api/v1/services/aigc/multimodal-generation/generation'
        assert request.headers['authorization']=='Bearer local-test-key'
        payload=json.loads(request.content)
        assert payload['model']=='qwen3.8-max'
        assert 'messages' not in payload
        assert payload['input']['messages'][0]['content']==[{'text':'系统提示'}]
        blocks=payload['input']['messages'][-1]['content']
        url=next(b['image'] for b in blocks if 'image' in b)
        assert base64.b64decode(url.split(',',1)[1])==png
        assert payload['parameters']['max_completion_tokens']==8192
        assert payload['parameters']['reasoning_effort']=='low'
        assert 'max_tokens' not in payload['parameters']
        assert payload['parameters']['result_format']=='message'
        return httpx.Response(200,json={'request_id':'private-id', 'output':{'choices':[
            {'message':{'role':'assistant','content':[{'text':'识别文字'}]},'finish_reason':'stop'}]},
            'usage':{'input_tokens':10,'output_tokens':5}})
    wire(monkeypatch,server)
    client=LLMClient(api_key='local-test-key',api_base=base,model='qwen3.8-max',provider='dashscope')
    assert await client.chat('用户文字','系统提示',images=[('[附图0]','image/png',png)],max_tokens=8192)=='识别文字'


async def test_dashscope_business_error_is_redacted(monkeypatch):
    wire(monkeypatch,lambda request:httpx.Response(200,json={
        'code':'InvalidApiKey','message':'private-key-and-document','request_id':'x'}))
    with pytest.raises(LLMError) as raised:
        await LLMClient(api_key='test',provider='dashscope').chat('user',images=[('[附图0]','image/png',make_image())])
    assert 'private-key-and-document' not in str(raised.value)


async def test_qwen_text_call_does_not_change_reasoning_default(monkeypatch):
    def server(request):
        assert 'reasoning_effort' not in json.loads(request.content)['parameters']
        return httpx.Response(200,json={'output':{'choices':[{'message':{'content':[{'text':'ok'}]}}]}})
    wire(monkeypatch,server)
    assert await LLMClient(api_key='test',provider='dashscope',model='qwen3.8-max').chat('文字')=='ok'
