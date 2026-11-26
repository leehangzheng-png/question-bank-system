"""Real HTTP, durable database and filesystem contracts for image drafts."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.database import Base, get_db
from app.main import app
from app.models.user import User
from app.services.auth_service import create_access_token
from app.services.image_service import image_service
from tests.image_fixtures import make_image


@pytest_asyncio.fixture
async def assets(tmp_path, monkeypatch):
    import app.database as database
    from app.config import settings
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path / 'bank.db'))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with factory() as db:
        db.add_all([User(username='a', role='admin', password_hash='test'),
                    User(username='b', role='admin', password_hash='test')])
        await db.commit()
    upload = tmp_path / 'uploads'
    upload.mkdir()
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(upload))
    monkeypatch.setattr(image_service, '_upload_root', upload)
    monkeypatch.setattr(database, 'async_session_factory', factory)
    async def dependency():
        async with factory() as db:
            try:
                yield db
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
    app.dependency_overrides[get_db] = dependency
    headers = {name: {'Authorization': 'Bearer ' + create_access_token({'sub': name})} for name in ['a','b']}
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        subject = (await client.post('/api/subjects/', json={'name':'资产科目'}, headers=headers['a'])).json()['data']
        question = (await client.post('/api/questions/', json={'subject_id':subject['id'], 'type':3,
            'content':'原题', 'answer':True}, headers=headers['a'])).json()['data']
        yield client, headers, factory, upload, subject, question
    app.dependency_overrides.clear()
    await engine.dispose()


async def draft_upload(assets, *, question=True, owner='a'):
    client, headers, _, _, _, q = assets
    response = await client.post('/api/images/drafts', headers=headers[owner],
        json={'question_id': q['id'] if question else None})
    assert response.status_code == 200, response.text
    draft = response.json()['data']['id']
    response = await client.post(f'/api/images/drafts/{draft}/upload', headers=headers[owner],
        files={'file':('pic.png',make_image(),'image/png')})
    assert response.status_code == 200, response.text
    return draft, response.json()['data']['path']


@pytest.mark.asyncio
async def test_legacy_unsaved_upload_survives_cleanup(assets):
    client, headers, _, upload, _, q = assets
    response = await client.post(f"/api/images/upload/{q['id']}", headers=headers['a'],
        files={'file':('pic.png',make_image(),'image/png')})
    path = response.json()['data']['path']
    assert (await client.post('/api/images/cleanup', headers=headers['a'])).status_code == 200
    assert (upload/path).is_file()


@pytest.mark.asyncio
async def test_new_question_can_upload_then_bind_draft(assets):
    client, headers, _, upload, subject, _ = assets
    draft, path = await draft_upload(assets, question=False)
    response = await client.post('/api/questions/', headers=headers['a'], json={
        'subject_id':subject['id'],'type':3,'content':'新题 {{img:0}}','answer':True,
        'images':[path], 'image_draft_id':draft})
    assert response.status_code == 200, response.text
    saved=response.json()['data']
    committed=saved['images'][0]
    assert committed.startswith(f"q/{saved['id']}/") and not committed.startswith('q/0/')
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert (upload/committed).is_file()
    assert not (upload/path).exists()
    assert (await client.get('/uploads/'+committed)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize('url', ['uploads', 'api'])
async def test_pending_image_private_to_uploader_even_for_other_admin(assets,url):
    client, headers, _, _, _, _ = assets
    _, path = await draft_upload(assets)
    endpoint = '/uploads/'+path if url=='uploads' else '/api/images/'+path.removeprefix('q/')
    assert (await client.get(endpoint)).status_code == 404
    assert (await client.get(endpoint,headers=headers['b'])).status_code == 404
    assert (await client.get(endpoint,headers=headers['a'])).status_code == 200


@pytest.mark.asyncio
async def test_other_admin_cannot_bind_cancel_renew_or_delete_pending_asset(assets):
    client, headers, _, upload, _, q = assets
    draft, path = await draft_upload(assets)
    response = await client.put(f"/api/questions/{q['id']}",headers=headers['b'],json={
        'content':'盗用 {{img:0}}', 'images':[path],'image_draft_id':draft})
    assert response.status_code == 403, response.text
    assert (await client.post(f'/api/images/drafts/{draft}/renew',headers=headers['b'])).status_code == 403
    assert (await client.delete(f'/api/images/drafts/{draft}',headers=headers['b'])).status_code == 403
    assert (await client.delete('/api/images/'+path.removeprefix('q/'),headers=headers['b'])).status_code == 403
    assert (upload/path).is_file()
    assert (await client.get(f"/api/questions/{q['id']}")).json()['data']['content']=='原题'


@pytest.mark.asyncio
async def test_cancelled_draft_is_reclaimed_and_cannot_be_saved(assets):
    client, headers, _, upload, _, q = assets
    draft, path = await draft_upload(assets)
    assert (await client.delete(f'/api/images/drafts/{draft}',headers=headers['a'])).status_code == 200
    assert (await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={
        'content':'迟到 {{img:0}}','images':[path],'image_draft_id':draft})).status_code == 409
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert not (upload/path).exists()


@pytest.mark.asyncio
async def test_stale_draft_cannot_overwrite_newer_question(assets):
    client, headers, _, upload, _, q = assets
    draft, path = await draft_upload(assets)
    assert (await client.put(f"/api/questions/{q['id']}",headers=headers['b'],json={'content':'较新版本'})).status_code == 200
    response = await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={
        'content':'覆盖 {{img:0}}','images':[path],'image_draft_id':draft})
    assert response.status_code == 409, response.text
    assert (upload/path).is_file()


@pytest.mark.asyncio
async def test_failed_save_keeps_active_draft_and_image(assets):
    client, headers, _, upload, _, q = assets
    draft, path = await draft_upload(assets)
    response = await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={
        'content':'越界 {{img:8}}','images':[path],'image_draft_id':draft})
    assert response.status_code == 422
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert (upload/path).is_file()
    assert (await client.post(f'/api/images/drafts/{draft}/renew',headers=headers['a'])).status_code == 200


@pytest.mark.asyncio
async def test_bound_asset_direct_delete_conflicts_and_shared_reference_survives(assets):
    client, headers, _, upload, subject, q = assets
    draft, path = await draft_upload(assets)
    assert (await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={
        'images':[path],'image_draft_id':draft})).status_code == 200
    assert (await client.delete('/api/images/'+path.removeprefix('q/'),headers=headers['a'])).status_code == 409
    assert (await client.post('/api/questions/',headers=headers['b'],json={
        'subject_id':subject['id'],'type':3,'content':'共享图片','answer':True,'images':[path]})).status_code == 200
    assert (await client.delete(f"/api/questions/{q['id']}",headers=headers['a'])).status_code == 200
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert (upload/path).is_file()


@pytest.mark.asyncio
async def test_question_delete_rollback_never_removes_file(assets):
    from app.api.questions import delete_question
    client, headers, factory, upload, _, q = assets
    draft,path=await draft_upload(assets)
    await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'images':[path],'image_draft_id':draft})
    async with factory() as db:
        await delete_question(q['id'],db,User(id=1,username='a',role='admin'))
        await db.rollback()
    assert (upload/path).is_file()
    assert (await client.get(f"/api/questions/{q['id']}")).status_code == 200


@pytest.mark.asyncio
async def test_unlink_failure_remains_durable_and_retries(assets,monkeypatch):
    client,headers,_,upload,_,_=assets
    draft,path=await draft_upload(assets)
    await client.delete(f'/api/images/drafts/{draft}',headers=headers['a'])
    original=image_service.delete
    def failed(reference):
        raise OSError('simulated file in use')
    monkeypatch.setattr(image_service,'delete',failed)
    assert (await client.post('/api/images/cleanup',headers=headers['a'])).status_code == 200
    assert (upload/path).is_file()
    monkeypatch.setattr(image_service,'delete',original)
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert not (upload/path).exists()


@pytest.mark.asyncio
async def test_untracked_historical_asset_has_grace_and_cannot_be_claimed(assets):
    client,headers,_,upload,_,q=assets
    path=image_service.save_bytes(make_image(),q['id'],0)
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert (upload/path).is_file()
    response=await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'images':[path]})
    assert response.status_code == 403,response.text


@pytest.mark.asyncio
async def test_cancel_during_disk_write_cannot_resurrect_upload(assets,monkeypatch):
    import threading
    client,headers,_,upload,_,q=assets
    response=await client.post('/api/images/drafts',headers=headers['a'],json={'question_id':q['id']})
    draft=response.json()['data']['id']
    started,release=threading.Event(),threading.Event()
    original=image_service.save_bytes
    def paused(*args,**kwargs):
        started.set()
        assert release.wait(10)
        return original(*args,**kwargs)
    monkeypatch.setattr(image_service,'save_bytes',paused)
    request=asyncio.create_task(client.post(f'/api/images/drafts/{draft}/upload',headers=headers['a'],
        files={'file':('pic.png',make_image(),'image/png')}))
    try:
        assert await asyncio.to_thread(started.wait,5)
        assert (await client.delete(f'/api/images/drafts/{draft}',headers=headers['a'])).status_code==200
    finally:
        release.set()
    assert (await request).status_code==409
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert not list(upload.glob('q/*/*'))


@pytest.mark.asyncio
async def test_tag_only_save_invalidates_previous_draft(assets):
    client,headers,_,_,_,q=assets
    draft,_=await draft_upload(assets)
    tag=(await client.post('/api/tags/',headers=headers['b'],json={'name':'更新标签'})).json()['data']
    changed=await client.put(f"/api/questions/{q['id']}",headers=headers['b'],json={'tag_ids':[tag['id']]})
    assert changed.status_code==200
    assert changed.json()['data']['updated_at']!=q['updated_at']
    response=await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'tag_ids':[], 'image_draft_id':draft})
    assert response.status_code==409,response.text


@pytest.mark.asyncio
async def test_expired_draft_is_not_renewable_or_bindable_and_is_reaped(assets):
    from app.models.image_asset import ImageDraft
    client,headers,factory,upload,_,q=assets
    draft,path=await draft_upload(assets)
    async with factory() as db:
        record=await db.get(ImageDraft,draft)
        record.expires_at=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(seconds=1)
        await db.commit()
    assert (await client.post(f'/api/images/drafts/{draft}/renew',headers=headers['a'])).status_code==409
    assert (await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'images':[path], 'image_draft_id':draft})).status_code==409
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert not (upload/path).exists()


@pytest.mark.asyncio
async def test_import_compensation_preserves_reference_reused_by_another_question(assets,monkeypatch):
    from app.services.import_service import ImportService
    import app.services.import_service as service
    client,headers,factory,upload,subject,q=assets
    draft,path=await draft_upload(assets)
    await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'images':[path],'image_draft_id':draft})
    second=(await client.post('/api/questions/',headers=headers['b'],json={'type':3,'subject_id':subject['id'],
        'content':'复用题目','answer':True,'images':[path]})).json()['data']
    await client.delete(f"/api/questions/{q['id']}",headers=headers['a'])
    monkeypatch.setattr(service,'async_session_factory',factory)
    await ImportService._cleanup_uncommitted_images({q['id']:[path]})
    assert (upload/path).is_file()
    assert (await client.get('/uploads/'+path)).status_code==200
    assert second['images']==[path]


@pytest.mark.asyncio
async def test_cleanup_cancellation_drains_unlink_before_releasing_fence(assets,monkeypatch):
    import threading
    from app.services import image_lifecycle
    client,headers,factory,upload,_,_=assets
    draft,path=await draft_upload(assets)
    await client.delete(f'/api/images/drafts/{draft}',headers=headers['a'])
    started,release=threading.Event(),threading.Event()
    original=image_service.delete
    def paused(reference):
        started.set()
        assert release.wait(10)
        return original(reference)
    monkeypatch.setattr(image_service,'delete',paused)
    task=asyncio.create_task(image_lifecycle.reap(factory))
    try:
        assert await asyncio.to_thread(started.wait,5)
        task.cancel()
        await asyncio.sleep(.1)
        assert not task.done(), 'cleanup must retain the fence until its unlink thread finishes'
    finally:
        release.set()
        try:
            await task
        except asyncio.CancelledError:
            pass
    assert not (upload/path).exists()


@pytest.mark.asyncio
async def test_smart_document_compensation_also_preserves_shared_reference(assets):
    from app.api.imports import _reconcile_smart_doc_commit
    client,headers,factory,upload,subject,q=assets
    draft,path=await draft_upload(assets)
    await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'images':[path],'image_draft_id':draft})
    await client.post('/api/questions/',headers=headers['b'],json={'type':3,'subject_id':subject['id'],
        'content':'智能导入图片复用','answer':True,'images':[path]})
    await client.delete(f"/api/questions/{q['id']}",headers=headers['a'])
    assert not await _reconcile_smart_doc_commit(factory,None,'missing',None,{q['id']:[path]},image_service)
    assert (upload/path).is_file()


@pytest.mark.asyncio
async def test_restore_revokes_pending_drafts_but_keeps_committed_images(assets):
    from app.services.image_lifecycle import revoke_after_restore
    client,headers,factory,upload,_,q=assets
    saved,path=await draft_upload(assets)
    await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'images':[path],'image_draft_id':saved})
    pending,pending_path=await draft_upload(assets)
    await revoke_after_restore(factory)
    assert (await client.post(f'/api/images/drafts/{pending}/renew',headers=headers['a'])).status_code==409
    await client.post('/api/images/cleanup',headers=headers['a'])
    assert (upload/path).is_file()
    assert not (upload/pending_path).exists()


@pytest.mark.asyncio
async def test_reader_ai_stays_readonly_and_admin_apply_invalidates_old_draft(assets,monkeypatch):
    from unittest.mock import AsyncMock
    import app.api.analyze as api
    client,headers,factory,_,_,q=assets
    async with factory() as db:
        db.add(User(username='reader-ai',role='editor',password_hash='test'))
        await db.commit()
    reader={'Authorization':'Bearer '+create_access_token({'sub':'reader-ai','role':'admin'})}
    from uuid import uuid4
    analysis=AsyncMock(return_value={'knowledge_points':[], 'suggested_tags':['AI新增标签'],
                                    'suggested_subject':'', 'difficulty_assessment':3})
    monkeypatch.setattr(api,'async_session_factory',factory)
    monkeypatch.setattr(api.suggest_service,'analyze',analysis)
    response=await client.post('/api/analyze/batch',headers=reader,json={'question_ids':[q['id']],'apply':True,'request_id':str(uuid4())})
    assert response.status_code==403
    analysis.assert_not_awaited()
    response=await client.post('/api/analyze/batch',headers=reader,json={'question_ids':[q['id']],'apply':False})
    assert response.status_code==200,response.text
    assert (await client.get(f"/api/questions/{q['id']}")).json()['data']['tags']==[]
    draft,_=await draft_upload(assets)
    response=await client.post('/api/analyze/batch',headers=headers['a'],json={'question_ids':[q['id']],'apply':True,'request_id':str(uuid4())})
    assert response.status_code==200,response.text
    latest=(await client.get(f"/api/questions/{q['id']}")).json()['data']
    assert latest['image_revision']>q['image_revision']
    assert latest['tags'][0]['name']=='AI新增标签'
    assert (await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'tag_ids':[],'image_draft_id':draft})).status_code==409


@pytest.mark.asyncio
async def test_database_outage_keeps_file_until_durable_discovery_can_recover(assets,monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession
    from app.services.import_service import ImportService
    import app.services.import_service as service
    from app.services import image_lifecycle as lifecycle
    from app.models.image_asset import ImageAsset
    _,_,factory,upload,_,q=assets
    path=image_service.save_bytes(make_image(),q['id'],0)
    class UnavailableCommit(AsyncSession):
        async def commit(self):
            raise RuntimeError('database unavailable')
    failed=async_sessionmaker(factory.kw['bind'],class_=UnavailableCommit,expire_on_commit=False)
    monkeypatch.setattr(service,'async_session_factory',failed)
    await ImportService._cleanup_image_paths([path])
    assert (upload/path).is_file()
    await lifecycle.reap(factory)
    async with factory() as db:
        asset=await db.get(ImageAsset,path)
        assert asset is not None and asset.user_id is None and asset.status=='ready'
        asset.lease_until=lifecycle.now()-timedelta(seconds=1)
        await db.commit()
    await lifecycle.reap(factory)
    assert not (upload/path).exists()


@pytest.mark.asyncio
async def test_save_and_cleanup_from_separate_sessions_preserve_committed_image(assets):
    from app.services.image_lifecycle import reap
    client,headers,factory,upload,_,q=assets
    draft,path=await draft_upload(assets)
    response,_=await asyncio.gather(client.put(f"/api/questions/{q['id']}",headers=headers['a'],
        json={'images':[path],'image_draft_id':draft}),reap(factory))
    assert response.status_code==200,response.text
    assert (upload/path).is_file()
    assert (await client.get('/uploads/'+path)).status_code==200


@pytest.mark.asyncio
async def test_revision_rejects_stale_draft_even_when_database_timestamps_are_identical(assets,monkeypatch):
    from app.services import image_lifecycle as lifecycle
    client,headers,_,_,_,q=assets
    frozen=lifecycle.now()
    monkeypatch.setattr(lifecycle,'now',lambda:frozen)
    first=await client.put(f"/api/questions/{q['id']}",headers=headers['b'],json={'content':'版本一'})
    draft,_=await draft_upload(assets)
    second=await client.put(f"/api/questions/{q['id']}",headers=headers['b'],json={'content':'版本二'})
    # Simulate a database column that truncates timestamp precision (MySQL).
    from sqlalchemy import update
    from app.models.question import Question
    async with assets[2]() as db:
        await db.execute(update(Question).where(Question.id==q['id']).values(updated_at=frozen))
        await db.commit()
    second=await client.get(f"/api/questions/{q['id']}")
    assert first.json()['data']['updated_at']==second.json()['data']['updated_at']
    assert first.json()['data']['image_revision']<second.json()['data']['image_revision']
    response=await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'content':'旧窗口覆盖','image_draft_id':draft})
    assert response.status_code==409


@pytest.mark.asyncio
async def test_nonexistent_question_upload_reserves_no_assets(assets):
    from sqlalchemy import select,func
    from app.models.image_asset import ImageAsset
    client,headers,factory,upload,_,_=assets
    response=await client.post('/api/images/upload/999999',headers=headers['a'],
        files={'file':('pic.png',make_image(),'image/png')})
    assert response.status_code==404
    async with factory() as db:
        assert (await db.execute(select(func.count()).select_from(ImageAsset))).scalar_one()==0
    assert not list(upload.glob('q/*/*'))


@pytest.mark.asyncio
async def test_active_export_protects_retired_image_until_task_finishes(assets):
    from uuid import uuid4
    from app.models.export_task import ExportTask
    from app.services import image_lifecycle as lifecycle
    client,headers,factory,upload,_,q=assets
    draft,path=await draft_upload(assets)
    await client.put(f"/api/questions/{q['id']}",headers=headers['a'],json={'images':[path],'image_draft_id':draft})
    task_id=uuid4().hex
    async with factory() as db:
        db.add(ExportTask(id=task_id,user_id=1,username='a',request_id=uuid4().hex,
            request_fingerprint='a'*64,kind='question_export',status='running',format='docx',watermark=False,
            parameters={},question_ids=[q['id']],total_count=1,processed_count=0,phase='reading',
            created_at=lifecycle.now(),expires_at=lifecycle.now()+timedelta(hours=1),runtime_generation=uuid4().hex))
        await db.commit()
    await client.delete(f"/api/questions/{q['id']}",headers=headers['a'])
    await lifecycle.reap(factory)
    assert (upload/path).is_file()
    async with factory() as db:
        task=await db.get(ExportTask,task_id)
        task.status='succeeded'
        await db.commit()
    await lifecycle.reap(factory)
    assert not (upload/path).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('status,expired,leased,expected', [
    ('ready',False,False,200), ('ready',True,False,404),
    ('confirming',True,True,200), ('confirming',True,False,404),
    ('completed',False,False,404), ('cancelled',False,False,404),
])
async def test_document_preview_is_owner_only_and_session_limited(assets,status,expired,leased,expected):
    from app.models.smart_doc_session import SmartDocSession
    client,headers,factory,upload,_,_=assets
    now=datetime.now(timezone.utc).replace(tzinfo=None)
    identifier='c'*32
    reference=f'smart_doc/{identifier}/img_0.png'
    image=upload/reference
    image.parent.mkdir(parents=True)
    image.write_bytes(make_image())
    (image.parent/'img_1.png').write_bytes(make_image())
    async with factory() as db:
        db.add(SmartDocSession(id=identifier,user_id=1,status=status,questions=[],
            image_urls=['/uploads/'+reference],image_count=1,created_at=now,
            expires_at=now+timedelta(minutes=-1 if expired else 30),
            lease_until=now+timedelta(minutes=5) if leased else None))
        await db.commit()
    for suffix in ['img_0.png','img_1.png','../img_0.png','img_00.png']:
        url=f'/uploads/smart_doc/{identifier}/{suffix}'
        assert (await client.get(url)).status_code==404
        assert (await client.get(url,headers=headers['b'])).status_code==404
    response=await client.get('/uploads/'+reference,headers=headers['a'])
    assert response.status_code==expected,response.text
    if expected==200:
        assert response.content==make_image()
        assert response.headers['cache-control']=='private, no-store'
        assert (await client.get(f'/uploads/smart_doc/{identifier}/img_1.png',headers=headers['a'])).status_code==404
