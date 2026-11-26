"""Upload HTTP budgets apply before multipart disk spooling."""
import json
from tempfile import SpooledTemporaryFile

import pytest
from fastapi import FastAPI, File, UploadFile
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.main import app


def multipart_header():
    return (b'--budget\r\nContent-Disposition: form-data; name="file"; '
            b'filename="sample.csv"\r\nContent-Type: text/csv\r\n\r\n')


async def request_chunks(application, path, chunks, headers):
    sent = []
    consumed = 0
    async def receive():
        nonlocal consumed
        if consumed >= len(chunks):
            return {"type": "http.disconnect"}
        chunk = chunks[consumed]
        consumed += 1
        return {"type": "http.request", "body": chunk,
                "more_body": consumed < len(chunks)}
    async def send(message):
        sent.append(message)
    scope = {"type": "http", "asgi": {"version": "3.0"},
             "http_version": "1.1", "method": "POST", "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"",
             "root_path": "", "headers": headers,
             "server": ("test", 80), "client": ("127.0.0.1", 1234)}
    await application(scope, receive, send)
    status = [message["status"] for message in sent
              if message["type"] == "http.response.start"]
    body = b"".join(message.get("body", b"") for message in sent
                    if message["type"] == "http.response.body")
    return status, body, consumed


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/imports/preview", "/api/imports/confirm",
                                   "/api/imports/smart-doc", "/api/images/upload/1",
                                   "/api/images/upload/-1", "/api/images/upload/+1",
                                   "/api/images/upload/invalid"])
async def test_declared_oversize_upload_rejected_before_body_receive(path, client, auth_headers):
    statuses, body, consumed = await request_chunks(
        app, path, [multipart_header(), b"never consume"],
        [(b"content-type", b"multipart/form-data; boundary=budget"),
         (b"content-length", b"9999999999"),
         (b"authorization", auth_headers["Authorization"].encode())],
    )
    assert statuses == [413]
    assert consumed == 0
    payload = json.loads(body)
    assert payload["code"] == 413
    assert payload["request_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("declared", [None, b"1"])
async def test_streamed_oversize_stops_spooling_and_closes_partial_files(
    monkeypatch, declared, client, auth_headers,
):
    monkeypatch.setattr(settings, "IMPORT_MAX_UPLOAD_MB", 1)
    # A real rolled temporary file verifies disk cleanup, not just a 413 status.
    files = []
    def create_spool(*args, **kwargs):
        spool = SpooledTemporaryFile(max_size=1)
        files.append(spool)
        return spool
    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", create_spool)
    headers = [(b"content-type", b"multipart/form-data; boundary=budget"),
               (b"authorization", auth_headers["Authorization"].encode())]
    if declared is not None:
        headers.append((b"content-length", declared))
    statuses, body, consumed = await request_chunks(
        app, "/api/imports/preview",
        [multipart_header(), b"x" * 4096, b"x" * (3 * 1024 * 1024),
         b"must not be consumed\r\n--budget--\r\n"], headers,
    )
    assert statuses == [413]
    assert consumed == 3
    assert json.loads(body)["code"] == 413
    assert files and all(spool.closed for spool in files)


@pytest.mark.asyncio
async def test_normal_upload_keeps_application_validation_and_cors(client, auth_headers):
    response = await client.post(
        "/api/imports/preview", files={"file": ("sample.doc", b"old office")},
        headers={**auth_headers, "Origin": "http://localhost:3000"},
    )
    assert response.status_code == 400
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert response.headers["x-request-id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("extra,expected", [(0, 200), (1, 413)])
async def test_request_budget_exact_boundary_and_one_byte_over(monkeypatch, extra, expected):
    from app.middleware.upload_budget import UploadRequestBudgetMiddleware
    monkeypatch.setattr(settings, "IMPORT_MAX_UPLOAD_MB", 1)
    monkeypatch.setattr(settings, "UPLOAD_FORM_OVERHEAD_KB", 1)
    application = FastAPI()
    @application.post("/api/imports/preview")
    async def upload(file: UploadFile = File(...)):
        return {"size": len(await file.read())}
    application.add_middleware(UploadRequestBudgetMiddleware, receive_only=True)
    application.add_middleware(UploadRequestBudgetMiddleware)
    header = multipart_header()
    footer = b"\r\n--budget--\r\n"
    payload_size = 1024 * 1024 + 1024 - len(header) - len(footer)
    statuses, body, _ = await request_chunks(
        application, "/api/imports/preview",
        [header, b"x" * (payload_size + extra), footer],
        [(b"content-type", b"multipart/form-data; boundary=budget")],
    )
    assert statuses == [expected]
    if expected == 200:
        assert json.loads(body)["size"] == payload_size


@pytest.mark.asyncio
@pytest.mark.parametrize("lengths", [[b"-1"], [b"invalid"], [b"1", b"2"]])
async def test_malformed_or_duplicate_content_length_is_rejected(lengths):
    statuses, _, consumed = await request_chunks(
        app, "/api/imports/preview", [b"must not consume"],
        [(b"content-length", value) for value in lengths],
    )
    assert statuses == [400]
    assert consumed == 0


@pytest.mark.asyncio
async def test_early_413_retains_cors_and_same_request_id(client):
    request_id = "12345678-1234-1234-1234-123456789abc"
    response = await client.post(
        "/api/imports/preview", content=b"small",
        headers={"Content-Length": "9999999999", "X-Request-ID": request_id,
                 "Origin": "http://localhost:3000"},
    )
    assert response.status_code == 413
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert response.headers["x-request-id"] == request_id
    assert response.json()["request_id"] == request_id


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [b"", b"\r\n--budget\r\nInvalid@Header: value\r\n\r\nbroken\r\n--budget--\r\n"])
async def test_rejected_malformed_multipart_closes_partial_spooled_files(
    monkeypatch, client, auth_headers, ending,
):
    files = []
    def create_spool(*args, **kwargs):
        spool = SpooledTemporaryFile(max_size=1)
        files.append(spool)
        return spool
    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", create_spool)
    try:
        statuses, _, _ = await request_chunks(
            app, "/api/imports/preview", [multipart_header(), b"x" * 4096, ending],
            [(b"content-type", b"multipart/form-data; boundary=budget"),
             (b"authorization", auth_headers["Authorization"].encode())],
        )
        assert statuses[0] in (400, 422)
        assert files and all(spool.closed for spool in files)
    finally:
        for spool in files:
            spool.close()
