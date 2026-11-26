"""Requests must not write share tokens or query values into app logs."""

import logging
import uuid
from pathlib import Path

import pytest
from loguru import logger

from app.logging_config import InterceptHandler
from app.main import app


@pytest.mark.asyncio
async def test_registered_routes_log_templates_without_path_tokens_or_query(client):
    secret = "SEC05-FAKE-SHARE-TOKEN"
    query_secret = "SEC05-FAKE-QUERY-SECRET"
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), format="{message}")

    async def successful_route(token: str):
        return {"ok": True}

    app.add_api_route("/__log_contract/{token}", successful_route, methods=["GET"])
    route = app.router.routes[-1]
    try:
        ok = await client.get(f"/__log_contract/{secret}?key={query_secret}")
        missing = await client.get(f"/api/share/{secret}?key={query_secret}")
        unknown = await client.get(f"/not-a-route/{secret}?key={query_secret}")
    finally:
        app.router.routes.remove(route)
        logger.remove(sink)

    assert ok.status_code == 200
    assert missing.status_code == 404
    assert unknown.status_code == 404
    rendered = "\n".join(messages)
    assert "/__log_contract/{token}" in rendered
    assert secret not in rendered
    assert query_secret not in rendered


@pytest.mark.asyncio
async def test_exception_log_does_not_include_request_token_or_exception_value(client):
    secret = "SEC05-FAKE-ERROR-TOKEN"
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), format="{message}")

    async def broken_route(token: str):
        raise RuntimeError(secret)

    app.add_api_route("/__log_contract_error/{token}", broken_route, methods=["GET"])
    route = app.router.routes[-1]
    try:
        with pytest.raises(RuntimeError):
            await client.get(f"/__log_contract_error/{secret}?key={secret}")
    finally:
        app.router.routes.remove(route)
        logger.remove(sink)

    rendered = "\n".join(messages)
    assert secret not in rendered
    assert "/__log_contract_error/{token}" in rendered


def test_uvicorn_access_record_is_not_forwarded_with_raw_request_target():
    secret = "SEC05-FAKE-ACCESS-TOKEN"
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), format="{message}")
    try:
        record = logging.LogRecord(
            name="uvicorn.access", level=logging.INFO, pathname=__file__, lineno=1,
            msg=f'127.0.0.1 - "GET /api/share/{secret}?key={secret} HTTP/1.1" 404',
            args=(), exc_info=None,
        )
        InterceptHandler().emit(record)
    finally:
        logger.remove(sink)

    assert secret not in "\n".join(messages)


def test_uvicorn_exception_record_does_not_forward_sensitive_exception_text():
    secret = "SEC05-FAKE-UVICORN-ERROR"
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), format="{message}")
    try:
        try:
            raise RuntimeError(secret)
        except RuntimeError:
            import sys

            exc_info = sys.exc_info()
        record = logging.LogRecord(
            name="uvicorn.error", level=logging.ERROR, pathname=__file__, lineno=1,
            msg=f"Exception in ASGI application: {secret}", args=(), exc_info=exc_info,
        )
        InterceptHandler().emit(record)
    finally:
        logger.remove(sink)

    assert secret not in "\n".join(messages)
    assert "RuntimeError" in "\n".join(messages)


@pytest.mark.asyncio
async def test_client_supplied_request_id_cannot_inject_arbitrary_log_text(client):
    secret = "SEC05-FAKE-HEADER-SECRET"
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), format="{extra[request_id]} {message}")
    try:
        response = await client.get("/api/health", headers={"X-Request-ID": secret})
    finally:
        logger.remove(sink)

    assert response.status_code == 200
    uuid.UUID(response.headers["X-Request-ID"])
    assert secret not in "\n".join(messages)


@pytest.mark.asyncio
async def test_valid_uuid_request_id_is_preserved_for_correlation(client):
    request_id = "18b3e038-67d0-4861-9333-568610549bef"
    response = await client.get("/api/health", headers={"X-Request-ID": request_id})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == request_id


def test_nginx_request_access_log_cannot_include_raw_share_url_or_query():
    config = (Path(__file__).resolve().parents[2] / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "access_log off;" in config
    assert "error_log /dev/stderr crit;" in config
