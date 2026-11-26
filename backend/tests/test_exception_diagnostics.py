"""未处理异常要能在日志里定位，同时不能把异常消息（可能含 token/题干）写进日志。

P2：500 的响应体是脱敏的，但此前日志只有异常类型，排障只能靠复现。这里钉住两件事：
1. 默认（DEBUG=False）日志包含调用链（文件名:行号:函数名），但不含异常消息与任何值；
2. DEBUG=True 才追加异常消息，且与响应体回显的范围一致。
"""
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from loguru import logger

from app.config import settings
from app.main import app

SECRET = 'P2-FAKE-SECRET-IN-MESSAGE'


async def _call_broken_route(messages: list[str]) -> str:
    async def broken_route():
        raise RuntimeError(SECRET)

    app.add_api_route('/__exception_diagnostics', broken_route)
    route = app.router.routes[-1]
    sink = logger.add(lambda message: messages.append(str(message)), format='{message}')
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                               base_url='http://test') as http:
            response = await http.get('/__exception_diagnostics',
                                      headers={'X-Request-ID': str(uuid.uuid4())})
    finally:
        app.router.routes.remove(route)
        logger.remove(sink)
    return response.text


@pytest.mark.asyncio
async def test_unhandled_exception_logs_call_chain_without_the_message(monkeypatch):
    monkeypatch.setattr(settings, 'DEBUG', False)
    messages: list[str] = []

    body = await _call_broken_route(messages)

    rendered = '\n'.join(messages)
    assert '未处理异常' in rendered and 'RuntimeError' in rendered
    assert 'broken_route' in rendered, '日志要指出异常发生在哪个函数，否则只能靠复现'
    assert 'exception_diagnostics' in rendered or 'test_exception_diagnostics' in rendered
    assert SECRET not in rendered, '异常消息里的值不许进日志（share token/题干片段都从这里流过）'
    assert SECRET not in body
    assert '服务器内部错误' in body


@pytest.mark.asyncio
async def test_debug_mode_adds_the_message_to_logs_but_is_the_only_place_it_appears(monkeypatch):
    monkeypatch.setattr(settings, 'DEBUG', True)
    messages: list[str] = []

    body = await _call_broken_route(messages)

    rendered = '\n'.join(messages)
    assert 'broken_route' in rendered
    assert SECRET in rendered, 'DEBUG 下日志要带异常消息，否则本地也难排障'
    assert SECRET in body, 'DEBUG 下响应体回显是既有行为（P1 的暴露面，本次不改）'
