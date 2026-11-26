"""Slow document filesystem cleanup must not freeze concurrent async requests."""
import asyncio
import os
from pathlib import Path
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.api import imports as api
from app.models.smart_doc_session import SmartDocSession
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner, PNG


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['durable-cancel', 'memory-cancel', 'durable-expiry', 'orphan-expiry', 'orphan-scan', 'memory-expiry'])
async def test_document_cleanup_keeps_event_loop_responsive(smart_doc_env, monkeypatch, operation):
    maker, upload_root, prepare = smart_doc_env
    sid = 'a' * 32
    folder = upload_root / 'smart_doc' / sid
    if operation in {'durable-cancel', 'durable-expiry'}:
        await prepare(sid)
        if operation == 'durable-expiry':
            async with maker() as db:
                row = await db.get(SmartDocSession, sid)
                row.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
                await db.commit()
    else:
        folder.mkdir(parents=True)
        (folder / 'img_0.png').write_bytes(PNG)
        if operation.startswith('memory-'):
            api._smart_doc_sessions[sid] = {'user_id': 9, 'created_at': time.time() - (3600 if operation == 'memory-expiry' else 0)}
        else:
            old = time.time() - 7200
            os.utime(folder, (old, old))

    entered, release = threading.Event(), threading.Event()
    original_delete, original_scan = shutil.rmtree, Path.iterdir

    def paused_delete(path, *args, **kwargs):
        if Path(path) == folder:
            entered.set()
            release.wait(3)
        return original_delete(path, *args, **kwargs)

    def paused_scan(path):
        if path == folder.parent:
            entered.set()
            release.wait(3)
        return original_scan(path)

    if operation == 'orphan-scan':
        monkeypatch.setattr(Path, 'iterdir', paused_scan)
    else:
        monkeypatch.setattr(shutil, 'rmtree', paused_delete)
    # Independent escape timer guarantees even a blocking old implementation cannot hang pytest.
    escape = threading.Timer(3, release.set)
    escape.daemon = True
    escape.start()
    from app.main import _cleanup_smart_doc_sessions
    cleanup = asyncio.create_task(api.cancel_smart_doc_import(sid, _owner())
                                  if operation.endswith('cancel') else
                                  _cleanup_smart_doc_sessions() if operation == 'memory-expiry' else
                                  api._evict_durable_doc_sessions())
    try:
        assert await asyncio.to_thread(entered.wait, 4), 'Cleanup never reached the controlled filesystem seam'
        await asyncio.sleep(0)
        assert not cleanup.done(), 'Slow document filesystem IO froze the event loop until cleanup completed'
        assert folder.exists(), 'Source pixels must survive until the filesystem operation completes'
    finally:
        release.set()
        escape.cancel()
        await cleanup
    assert not folder.exists()
    if operation == 'memory-cancel':
        assert sid not in api._smart_doc_sessions


@pytest.mark.asyncio
async def test_cancelled_request_waits_for_its_image_cleanup_worker(smart_doc_env, monkeypatch):
    _maker, upload_root, prepare = smart_doc_env
    sid = 'b' * 32
    await prepare(sid)
    folder = upload_root / 'smart_doc' / sid
    entered, release = threading.Event(), threading.Event()
    original_delete = shutil.rmtree

    def paused_delete(path, *args, **kwargs):
        if Path(path) == folder:
            entered.set()
            release.wait(3)
        return original_delete(path, *args, **kwargs)

    monkeypatch.setattr(shutil, 'rmtree', paused_delete)
    escape = threading.Timer(3, release.set)
    escape.daemon = True
    escape.start()
    cleanup = asyncio.create_task(api.cancel_smart_doc_import(sid, _owner()))
    try:
        assert await asyncio.to_thread(entered.wait, 4)
        assert not cleanup.done(), 'Cleanup blocked the event loop before cancellation could arrive'
        cleanup.cancel()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not cleanup.done(), 'Cancelled request returned while its filesystem worker was still running'
        assert folder.exists()
    finally:
        release.set()
        escape.cancel()
        try:
            await cleanup
        except asyncio.CancelledError:
            assert not folder.exists(), 'Request cancellation abandoned its image deletion worker'


@pytest.mark.asyncio
async def test_cancelled_word_parse_settles_before_source_delete_and_compensates_images(smart_doc_env,monkeypatch):
    from io import BytesIO
    from docx import Document
    from fastapi import UploadFile
    _maker,upload_root,_prepare=smart_doc_env
    sid='c'*32
    folder=upload_root/'smart_doc'/sid
    entered,release,finished=threading.Event(),threading.Event(),threading.Event()
    observed=[]
    def parse(source,filename):
        entered.set()
        try:
            assert release.wait(3)
            observed.append(Path(source).exists())
            folder.mkdir(parents=True)
            (folder/'img_0.png').write_bytes(PNG)
            return {'session_id':sid,'text':'1. 原卷题目 {{img:0}}','image_count':1,
                    'image_urls':[f'/uploads/smart_doc/{sid}/img_0.png'],'extraction':{}}
        finally:
            finished.set()
    monkeypatch.setattr(api.smart_doc_parser,'parse',parse)
    doc=Document();doc.add_paragraph('1. 原卷题目')
    data=BytesIO();doc.save(data)
    request=asyncio.create_task(api.smart_doc_import(
        UploadFile(file=BytesIO(data.getvalue()),filename='cancelled.docx'),_owner()))
    escape=threading.Timer(3,release.set);escape.daemon=True;escape.start()
    try:
        assert await asyncio.to_thread(entered.wait,3)
        request.cancel()
        await asyncio.sleep(.03)
        assert not request.done(),'Cancelled request abandoned its Word conversion thread'
    finally:
        release.set();escape.cancel()
        try:
            await request
        except asyncio.CancelledError:
            pass
        assert await asyncio.to_thread(finished.wait,3)
    assert observed==[True],'Source removed while the Word worker still owned it'
    assert not folder.exists(),'Cancelled preview left unpublished images'
