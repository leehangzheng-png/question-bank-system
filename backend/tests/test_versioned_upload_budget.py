"""Version aliases keep the same pre-multipart HTTP budget and cleanup."""
import json
from tempfile import SpooledTemporaryFile
import pytest
from app.config import settings
from app.main import app
from tests.test_upload_request_budget import multipart_header, request_chunks


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['/api/v1/imports/preview', '/api/v1/imports/confirm',
    '/api/v1/imports/smart-doc', '/api/v1/images/upload/1', '/api/v1/images/upload/invalid'])
async def test_versioned_declared_oversize_never_receives_body(path):
    statuses, body, consumed = await request_chunks(app, path, [b'never receive'],
        [(b'content-length', b'9999999999'), (b'origin', b'http://localhost:3000')])
    assert statuses == [413]
    assert consumed == 0
    assert json.loads(body)['request_id']


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['/api/v1/imports/preview', '/api/v1/images/upload/1'])
@pytest.mark.parametrize('declared', [None, b'1'])
async def test_versioned_stream_budget_stops_and_closes_partial_files(path, declared, monkeypatch, client, auth_headers):
    monkeypatch.setattr(settings, 'IMPORT_MAX_UPLOAD_MB', 1)
    monkeypatch.setattr(settings, 'MAX_UPLOAD_SIZE_MB', 1)
    files = []
    def spool(*args, **kwargs):
        file = SpooledTemporaryFile(max_size=1)
        files.append(file)
        return file
    monkeypatch.setattr('starlette.formparsers.SpooledTemporaryFile', spool)
    headers = [(b'content-type', b'multipart/form-data; boundary=budget'),
        (b'authorization', auth_headers['Authorization'].encode())]
    if declared is not None:
        headers.append((b'content-length', declared))
    try:
        statuses, body, consumed = await request_chunks(app, path,
            [multipart_header(), b'x' * 4096, b'x' * (3 * 1024 * 1024), b'never receive'], headers)
        assert statuses == [413]
        assert consumed == 3
        assert json.loads(body)['code'] == 413
        assert files and all(file.closed for file in files)
    finally:
        for file in files:
            file.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['/api/v1/imports/preview', '/api/v1/images/upload/1'])
async def test_versioned_interrupted_multipart_closes_files(path, monkeypatch, client, auth_headers):
    files = []
    def spool(*args, **kwargs):
        file = SpooledTemporaryFile(max_size=1)
        files.append(file)
        return file
    monkeypatch.setattr('starlette.formparsers.SpooledTemporaryFile', spool)
    try:
        statuses, _, _ = await request_chunks(app, path, [multipart_header(), b'x' * 4096, b''],
            [(b'content-type', b'multipart/form-data; boundary=budget'),
             (b'authorization', auth_headers['Authorization'].encode())])
        assert statuses[0] in (400, 422)
        assert files and all(file.closed for file in files)
    finally:
        for file in files:
            file.close()
