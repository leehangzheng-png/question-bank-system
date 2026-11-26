"""Error request IDs survive CORS, aliases, and the outer unhandled-error path."""
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from app.main import app


@pytest.mark.asyncio
@pytest.mark.parametrize('origin', ['http://localhost:3000', 'http://127.0.0.1:3000'])
@pytest.mark.parametrize('path,status', [('/api/imports/history', 401), ('/api/v1/imports/history', 401),
    ('/api/questions/?page=bad', 422)])
async def test_handled_errors_expose_request_id_to_browser(client, origin, path, status):
    identifier = str(uuid.uuid4())
    response = await client.get(path, headers={'Origin': origin, 'X-Request-ID': identifier})
    assert response.status_code == status
    assert response.headers['x-request-id'] == identifier
    assert response.headers['access-control-allow-origin'] == origin
    assert 'x-request-id' in response.headers.get('access-control-expose-headers', '').lower()


@pytest.mark.asyncio
@pytest.mark.parametrize('origin', ['http://localhost:3000', 'http://127.0.0.1:3000', 'https://untrusted.invalid'])
async def test_unhandled_errors_return_same_trace_and_only_allow_configured_origins(client, origin):
    async def broken():
        raise RuntimeError('isolated error fixture')
    app.add_api_route('/__trace_fixture', broken)
    route = app.router.routes[-1]
    identifier = str(uuid.uuid4())
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url='http://test') as http:
            response = await http.get('/__trace_fixture', headers={'Origin': origin, 'X-Request-ID': identifier})
        assert response.status_code == 500
        assert response.headers['x-request-id'] == identifier
        assert response.json()['request_id'] == identifier
        if origin.startswith('http://'):
            assert response.headers['access-control-allow-origin'] == origin
            assert 'x-request-id' in response.headers['access-control-expose-headers'].lower()
            assert 'origin' in response.headers['vary'].lower()
        else:
            assert 'access-control-allow-origin' not in response.headers
    finally:
        app.router.routes.remove(route)
