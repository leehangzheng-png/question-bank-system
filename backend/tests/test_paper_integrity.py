"""BIZ-03: real API transactions preserve paper metadata, references and versions."""
import asyncio
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.database import Base, install_sqlite_foreign_keys
from app.main import app
from app.models.user import User
from app.models.subject import Subject
from app.models.question import Question
from app.models.paper import Paper
from app.services.auth_service import create_access_token


@pytest_asyncio.fixture
async def paper_db(tmp_path, monkeypatch):
    import app.database as database
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path / "papers.db"}',
                                 connect_args={'timeout': 2})
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with maker() as db:
        user = User(username='paper-owner', password_hash='test-only', role='admin')
        other = User(username='paper-other', password_hash='test-only', role='user')
        subject = Subject(name='Paper subject')
        db.add_all([user, other, subject]); await db.flush()
        questions = [Question(subject_id=subject.id, type=3, content=f'Paper question {i}',
                              answer=False, difficulty=3) for i in range(3)]
        db.add_all(questions); await db.flush()
        qids = [q.id for q in questions]
        paper = Paper(user_id=user.id, title='Original', description='Old description',
            question_ids_order=[{'qid': qids[0], 'score': 5}], total_score=5,
            time_limit_minutes=60)
        db.add(paper); await db.commit()
        ids = {'paper': paper.id, 'qids': qids}
    monkeypatch.setattr(database, 'async_session_factory', maker)
    monkeypatch.setattr(database, 'engine', engine)
    headers = {'Authorization': 'Bearer ' + create_access_token(data={'sub': 'paper-owner', 'role': 'admin'})}
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url='http://test', headers=headers) as client:
            yield client, maker, ids
    finally:
        await engine.dispose()


async def paper_snapshot(maker):
    async with maker() as db:
        return [dict(row) for row in (await db.execute(
            select(*Paper.__table__.columns).order_by(Paper.id))).mappings()]


@pytest.mark.asyncio
async def test_create_rejects_missing_reference_without_writing(paper_db):
    client, maker, ids = paper_db
    before = await paper_snapshot(maker)
    r = await client.post('/api/papers/', json={'title': 'Invalid',
        'question_ids_order': [{'qid': 99999, 'score': 5}]})
    assert r.status_code == 404, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
async def test_create_rejects_duplicate_reference_without_writing(paper_db):
    client, maker, ids = paper_db
    before = await paper_snapshot(maker)
    r = await client.post('/api/papers/', json={'title': 'Duplicate',
        'question_ids_order': [{'qid': ids['qids'][0], 'score': 5}] * 2})
    assert r.status_code == 422, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
async def test_atomic_save_clears_nullable_fields_and_question_list(paper_db):
    client, maker, ids = paper_db
    r = await client.put(f'/api/papers/{ids["paper"]}', json={'version': 1,
        'title': 'Empty', 'description': None, 'time_limit_minutes': None,
        'question_ids_order': []})
    assert r.status_code == 200, r.text
    detail = (await client.get(f'/api/papers/{ids["paper"]}')).json()['data']
    assert (detail['title'], detail['description'], detail['time_limit_minutes'],
        detail['question_count'], detail['total_score'], detail['questions']) == ('Empty', None, None, 0, 0, [])
    assert detail['version'] == 2


@pytest.mark.asyncio
async def test_stale_editor_cannot_overwrite_first_save(paper_db):
    client, maker, ids = paper_db
    url = f'/api/papers/{ids["paper"]}'
    first = await client.put(url, json={'version': 1, 'title': 'First'})
    assert first.status_code == 200, first.text
    before = await paper_snapshot(maker)
    stale = await client.put(url, json={'version': 1, 'title': 'Stale'})
    assert stale.status_code == 409, stale.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
async def test_invalid_atomic_save_keeps_metadata_and_version(paper_db):
    client, maker, ids = paper_db
    before = await paper_snapshot(maker)
    r = await client.put(f'/api/papers/{ids["paper"]}', json={'version': 1,
        'title': 'Must roll back', 'question_ids_order': [{'qid': 99999, 'score': 5}]})
    assert r.status_code == 404, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('suffix,payload', [('', {'title': 'Change'}),
    ('/add-questions', {'items': [{'qid': 2, 'score': 7}]}),
    ('/remove-questions', {'qids': [1]}), ('/reorder', {'items': []})])
async def test_every_edit_requires_version(paper_db, suffix, payload):
    client, maker, ids = paper_db
    before = await paper_snapshot(maker)
    r = await client.request('PUT' if not suffix else 'POST',
        f'/api/papers/{ids["paper"]}{suffix}', json=payload)
    assert r.status_code == 422, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('suffix,payload', [('', {'title': 'Stale'}),
    ('/add-questions', {'items': [{'qid': 2, 'score': 7}]}),
    ('/remove-questions', {'qids': [1]}), ('/reorder', {'items': []})])
async def test_every_edit_rejects_stale_version(paper_db, suffix, payload):
    client, maker, ids = paper_db
    await client.put(f'/api/papers/{ids["paper"]}', json={'version': 1, 'title': 'Winner'})
    before = await paper_snapshot(maker)
    r = await client.request('PUT' if not suffix else 'POST',
        f'/api/papers/{ids["paper"]}{suffix}', json={'version': 1, **payload})
    assert r.status_code == 409, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
async def test_delete_requires_current_version(paper_db):
    client, maker, ids = paper_db
    url = f'/api/papers/{ids["paper"]}'
    before = await paper_snapshot(maker)
    assert (await client.delete(url)).status_code == 422
    assert await paper_snapshot(maker) == before
    assert (await client.put(url, json={'version': 1, 'title': 'New'})).status_code == 200
    before = await paper_snapshot(maker)
    assert (await client.delete(url, params={'version': 1})).status_code == 409
    assert await paper_snapshot(maker) == before
    assert (await client.delete(url, params={'version': 2})).status_code == 200
    assert await paper_snapshot(maker) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('item', [{'qid': True}, {'qid': '1'}, {'qid': 1.0},
    {'qid': 9223372036854775808}, {'qid': 1, 'score': True},
    {'qid': 1, 'score': '5'}, {'qid': 1, 'score': -1}, {'qid': 1, 'score': 101},
    {'qid': 1, 'score': None}, {'qid': 1, 'preview': True}])
async def test_invalid_question_item_is_422_without_writes(paper_db, item):
    client, maker, ids = paper_db
    before = await paper_snapshot(maker)
    r = await client.post('/api/papers/', json={'title': 'Invalid', 'question_ids_order': [item]})
    assert r.status_code == 422, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('payload', [{'version': True}, {'version': '1'}, {'version': 1.0},
    {'version': 0}, {'version': 9223372036854775808}, {'version': 1, 'title': None},
    {'version': 1, 'title': '  '}, {'version': 1, 'time_limit_minutes': True},
    {'version': 1, 'question_ids_order': None}, {'version': 1, 'preview_only': True}])
async def test_invalid_save_contract_is_422_without_writes(paper_db, payload):
    client, maker, ids = paper_db
    before = await paper_snapshot(maker)
    r = await client.put(f'/api/papers/{ids["paper"]}', json=payload)
    assert r.status_code == 422, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
async def test_two_simultaneous_saves_have_one_winner(paper_db):
    client, maker, ids = paper_db
    replies = await asyncio.gather(*[client.put(f'/api/papers/{ids["paper"]}',
        json={'version': 1, 'title': name, 'question_ids_order': [{'qid': qid, 'score': score}]})
        for name, qid, score in [('A', 2, 7), ('B', 3, 9)]])
    assert sorted(r.status_code for r in replies) == [200, 409], [r.text for r in replies]
    winner = next(r.json()['data'] for r in replies if r.status_code == 200)
    stored = (await paper_snapshot(maker))[0]
    assert stored['title'] == winner['title']
    assert stored['total_score'] == (7 if winner['title'] == 'A' else 9)
    assert stored['version'] == 2


@pytest.mark.asyncio
async def test_add_remove_reorder_preserve_counts_scores_and_increment_versions(paper_db):
    client, maker, ids = paper_db
    url = f'/api/papers/{ids["paper"]}'
    r = await client.post(url + '/add-questions', json={'version': 1, 'items': [{'qid': 2, 'score': 7}]})
    assert r.status_code == 200, r.text
    assert (r.json()['data']['version'], r.json()['data']['total_score']) == (2, 12)
    r = await client.post(url + '/reorder', json={'version': 2,
        'items': [{'qid': 2, 'score': 3}, {'qid': 1, 'score': 8}]})
    assert r.status_code == 200, r.text
    detail = (await client.get(url)).json()['data']
    assert [(q['qid'], q['score']) for q in detail['questions']] == [(2, 3), (1, 8)]
    assert detail['total_score'] == 11
    r = await client.post(url + '/remove-questions', json={'version': 3, 'qids': [2]})
    assert r.status_code == 200, r.text
    assert r.json()['data']['total_score'] == 8
    r = await client.post(url + '/reorder', json={'version': 4, 'items': []})
    assert r.status_code == 200, r.text
    assert (r.json()['data']['version'], r.json()['data']['question_count'], r.json()['data']['total_score']) == (5, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('suffix,payload,status', [('/add-questions', {'items': [{'qid': 1, 'score': 5}]}, 422),
    ('/add-questions', {'items': [{'qid': 99999, 'score': 5}]}, 404),
    ('/remove-questions', {'qids': [2]}, 422),
    ('/remove-questions', {'qids': [1, 1]}, 422),
    ('/reorder', {'items': [{'qid': 99999, 'score': 5}]}, 404)])
async def test_invalid_incremental_edits_preserve_entire_paper(paper_db, suffix, payload, status):
    client, maker, ids = paper_db
    before = await paper_snapshot(maker)
    r = await client.post(f'/api/papers/{ids["paper"]}{suffix}', json={'version': 1, **payload})
    assert r.status_code == status, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
async def test_omitted_nullable_fields_are_preserved(paper_db):
    client, maker, ids = paper_db
    r = await client.put(f'/api/papers/{ids["paper"]}', json={'version': 1, 'title': 'Title only'})
    assert r.status_code == 200, r.text
    stored = (await paper_snapshot(maker))[0]
    assert (stored['description'], stored['time_limit_minutes'], stored['question_ids_order']) == (
        'Old description', 60, [{'qid': 1, 'score': 5}])


@pytest.mark.asyncio
async def test_question_deletion_invalidates_open_editor_version(paper_db):
    client, maker, ids = paper_db
    assert (await client.delete('/api/questions/1')).status_code == 200
    before = await paper_snapshot(maker)
    assert (before[0]['version'], before[0]['total_score'], before[0]['question_ids_order']) == (2, 0, [])
    r = await client.put(f'/api/papers/{ids["paper"]}', json={'version': 1, 'title': 'Stale',
        'question_ids_order': [{'qid': 1, 'score': 5}]})
    assert r.status_code == 409, r.text
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
async def test_question_delete_racing_save_never_resurrects_reference(paper_db):
    client, maker, ids = paper_db
    saved, deleted = await asyncio.gather(client.put(f'/api/papers/{ids["paper"]}', json={'version': 1,
        'title': 'Changed', 'question_ids_order': [{'qid': 1, 'score': 8}, {'qid': 2, 'score': 3}]}),
        client.delete('/api/questions/1'))
    assert deleted.status_code == 200, deleted.text
    assert saved.status_code in (200, 409), saved.text
    stored = (await paper_snapshot(maker))[0]
    if saved.status_code == 200:
        assert (stored['title'], stored['version'], stored['question_ids_order'], stored['total_score']) == (
            'Changed', 3, [{'qid': 2, 'score': 3}], 3)
    else:
        assert (stored['title'], stored['version'], stored['question_ids_order'], stored['total_score']) == (
            'Original', 2, [], 0)


@pytest.mark.asyncio
async def test_strip_refreshes_preloaded_paper_and_preserves_committed_edit(paper_db):
    from app.repositories.paper_repo import PaperRepo
    client, maker, ids = paper_db
    async with maker() as old:
        await old.get(Paper, ids['paper'])
        r = await client.put(f'/api/papers/{ids["paper"]}', json={'version': 1, 'title': 'Keep edit',
            'question_ids_order': [{'qid': 1, 'score': 8}, {'qid': 2, 'score': 3}]})
        assert r.status_code == 200, r.text
        await PaperRepo().strip_questions(old, {1})
        await old.commit()
    stored = (await paper_snapshot(maker))[0]
    assert (stored['title'], stored['version'], stored['question_ids_order'], stored['total_score']) == (
        'Keep edit', 3, [{'qid': 2, 'score': 3}], 3)


@pytest.mark.asyncio
async def test_failed_save_after_write_rolls_back_metadata_items_and_version(paper_db, monkeypatch):
    from app.services.paper_service import paper_service
    client, maker, ids = paper_db
    before = await paper_snapshot(maker)
    real = paper_service.mutate
    async def fail_after_write(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError('injected failure after atomic update')
    monkeypatch.setattr(paper_service, 'mutate', fail_after_write)
    r = await client.put(f'/api/papers/{ids["paper"]}', json={'version': 1, 'title': 'Rejected',
        'description': None, 'time_limit_minutes': None, 'question_ids_order': []})
    assert r.status_code == 500
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('items,total', [([{'qid': 99999, 'score': 5}], 5),
    ([{'qid': 1, 'score': 5}] * 2, 10), ([{'qid': 1, 'score': -1}], -1),
    ([{'qid': 1, 'score': 5}], 100)])
async def test_historical_invalid_paper_is_explicit_conflict_not_partial_detail(paper_db, items, total):
    from sqlalchemy import update
    client, maker, ids = paper_db
    async with maker() as db:
        await db.execute(update(Paper).values(question_ids_order=items, total_score=total))
        await db.commit()
    before = await paper_snapshot(maker)
    assert (await client.get(f'/api/papers/{ids["paper"]}')).status_code == 409
    assert (await client.post(f'/api/papers/{ids["paper"]}/export', json={'format': 'docx'})).status_code == 409
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['docx', 'pdf'])
@pytest.mark.parametrize('cancelled', [False, True])
async def test_export_holds_image_fence_until_real_render_finishes(paper_db, tmp_path, monkeypatch, format, cancelled):
    import base64
    import io
    import threading
    from datetime import timedelta
    from zipfile import ZipFile
    from sqlalchemy import update
    from app.config import settings
    from app.models.image_asset import ImageAsset
    from app.services import image_lifecycle as assets
    from app.services.image_service import ImageService
    from app.services.exporters.paper_word_exporter import PaperWordExporter
    from app.services.exporters.paper_pdf_exporter import PaperPdfExporter
    client, maker, ids = paper_db
    root = tmp_path / 'images'
    source = root / 'q/1/source.png'
    source.parent.mkdir(parents=True)
    source.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='))
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(root))
    async with maker() as db:
        await db.execute(update(Question).where(Question.id == 1).values(
            content='Rendered picture {{img:0}}', images=['q/1/source.png']))
        db.add(ImageAsset(path='q/1/source.png', user_id=1, status='ready',
            lease_until=assets.now() - timedelta(seconds=1), created_at=assets.now(), attempts=0))
        await db.commit()
    started, release = threading.Event(), threading.Event()
    exporter_class = PaperWordExporter if format == 'docx' else PaperPdfExporter
    real = exporter_class.export
    def paused(self, *args, **kwargs):
        started.set()
        if not release.wait(8):
            raise RuntimeError('test render barrier timed out')
        return real(self, *args, **kwargs)
    monkeypatch.setattr(exporter_class, 'export', paused)
    if cancelled:
        from contextlib import asynccontextmanager
        import app.database as database
        from app.api.papers import export_paper
        from app.schemas.paper_schema import PaperExportRequest
        async def direct_request():
            from starlette.requests import Request
            scope = {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}
            async with asynccontextmanager(database.get_db)(Request(scope)) as db:
                user = await db.get(User, 1)
                await export_paper(body=PaperExportRequest(format=format), paper_id=ids['paper'], db=db, current_user=user)
        exporting = asyncio.create_task(direct_request())
    else:
        exporting = asyncio.create_task(client.post(f'/api/papers/{ids["paper"]}/export', json={'format': format}))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        if cancelled:
            exporting.cancel()
        deleting = await client.delete('/api/questions/1')
        if deleting.status_code == 200:
            await assets.reap(factory=maker, image_store=ImageService())
        assert deleting.status_code == 409, deleting.text
        assert source.exists()
    finally:
        release.set()
        if cancelled:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(exporting, 5)
        else:
            exported = await asyncio.wait_for(exporting, 5)
    if not cancelled:
        assert exported.status_code == 200, exported.text[:200]
        if format == 'docx':
            with ZipFile(io.BytesIO(exported.content)) as document:
                assert len([name for name in document.namelist() if name.startswith('word/media/')]) == 1
                assert '图片不可用' not in document.read('word/document.xml').decode('utf-8')
        else:
            assert b'/Subtype /Image' in exported.content
    assert (await client.delete('/api/questions/1')).status_code == 200
    assert await assets.reap(factory=maker, image_store=ImageService()) == 1
    assert not source.exists()
