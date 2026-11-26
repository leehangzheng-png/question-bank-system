"""Import boundaries: real persistence, provenance, defaults and atomic audit."""
import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, UploadFile
from sqlalchemy import event, select

from app.api import imports
from app.config import settings
from app.exceptions import BadRequestError
from app.models.import_record import ImportRecord
from app.models.question import Question
from app.models.smart_doc_session import SmartDocSession
from app.models.subject import Subject
from app.schemas.import_schema import ImportHistoryItem, QuickImportRequest
from app.services.import_audit import snapshot_digest
from app.services.parsers.base_parser import ParsedQuestion
from tests.test_import_image_integrity import import_env  # noqa: F401
from tests.test_smart_text_draft import text_draft_env, _single_preview, _owner  # noqa: F401
from tests.test_smart_doc_commit_integrity import smart_doc_env, _valid_upload_bytes  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['unset', 'missing-default', 'invalid-override', 'bad-source', 'bad-tag', 'bad-choice'])
async def test_legacy_file_targets_fail_before_backup_or_any_writes(import_env, tmp_path, monkeypatch, case):
    import app.services.import_service as service_module
    service, maker, subject, uploads, set_questions = import_env
    monkeypatch.setattr(settings, 'IMPORT_DEFAULT_SUBJECT_ID', None if case == 'unset' else 999)
    set_questions([ParsedQuestion(type=1 if case == 'bad-choice' else 5,
        subject_id=999 if case == 'bad-source' else None, row_index=1,
        content='Source', options=['only-one'] if case == 'bad-choice' else None, answer='A')])
    chosen = None if case in {'unset', 'missing-default', 'bad-source'} else 999 if case == 'invalid-override' else subject
    with pytest.raises(BadRequestError):
        await service.confirm(tmp_path / 'fixture.docx', 'docx', ['row_1'],
            subject_id=chosen, tag_ids=[999] if case == 'bad-tag' else [])
    service_module.backup_service.create.assert_not_awaited()
    async with maker() as db:
        assert not (await db.execute(select(Question))).scalars().all()
        assert not (await db.execute(select(ImportRecord))).scalars().all()
    assert not uploads.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('source_subject,configured,override,expected', [(None,7,None,7), (7,None,None,7), (7,999,1,1)])
async def test_explicit_default_or_source_or_override_is_resolved(import_env, tmp_path, monkeypatch,
        source_subject, configured, override, expected):
    service, maker, _, _, set_questions = import_env
    async with maker.begin() as db:
        db.add(Subject(id=7, name='Explicit configured subject'))
    monkeypatch.setattr(settings, 'IMPORT_DEFAULT_SUBJECT_ID', configured)
    set_questions([ParsedQuestion(type=5, subject_id=source_subject, row_index=1, content='Source', answer='A')])
    await service.confirm(tmp_path / 'fixture.docx', 'docx', ['row_1'], subject_id=override)
    async with maker() as db:
        assert (await db.execute(select(Question))).scalar_one().subject_id == expected


@pytest.mark.asyncio
async def test_real_file_http_audit_retains_original_name_and_complete_counts(import_env, tmp_path, monkeypatch):
    import app.services.import_service as service_module
    service, maker, subject, _, _ = import_env
    content = b'type,content,options,answer\n1,Good,A|B,A\n1,Good,A|B,A\n1,,A|B,A\n'
    source = tmp_path / 'temporary-random-name.csv'
    source.write_bytes(content)
    preview = await service.preview(source, 'csv')
    backup = SimpleNamespace(id=81, path='C:/private/backups/never-expose.zip')
    monkeypatch.setattr(service_module.backup_service, 'create', AsyncMock(return_value=backup))
    monkeypatch.setattr(imports, 'import_service', service)
    app = FastAPI()
    app.include_router(imports.router)
    app.dependency_overrides[imports.get_admin_user] = lambda: SimpleNamespace(id=9)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/confirm', data={'selected_tokens': '["row_2","row_3"]',
            'subject_id': str(subject), 'source_fingerprint': preview['source_fingerprint']},
            files={'file': ('原始试题.csv', content, 'text/csv')})
        assert response.status_code == 200, response.text
        result = response.json()['data']
        history = (await client.get('/history')).json()['data']
        detail = (await client.get(f"/history/{result['import_id']}")).json()['data']
    assert result['filename'] == '原始试题.csv'
    assert (result['total'],result['success'],result['fail'],result['duplicates_skipped']) == (3,1,1,1)
    assert result['backup_id'] == 81
    assert history == [detail]
    assert (detail['owner_id'],detail['source_kind'],detail['source_digest']) == (9,'file',hashlib.sha256(content).hexdigest())
    assert detail['errors'] == result['errors'] == [{'row':4,'reason':'题目内容为空'}]
    assert detail['duplicates_skipped'] == 1
    for payload in [result, detail]:
        assert 'backup_path' not in payload
        assert 'private' not in json.dumps(payload)


@pytest.mark.asyncio
async def test_file_audit_failure_rolls_back_questions_and_assets(import_env, tmp_path):
    from tests.image_fixtures import make_image
    service, maker, subject, uploads, set_questions = import_env
    set_questions([ParsedQuestion(type=5, subject_id=subject, row_index=1,
        content='Audit rollback {{img:0}}',answer='A',images=[make_image()])])
    def reject_audit(*_):
        raise RuntimeError('audit write failed')
    event.listen(ImportRecord, 'before_insert', reject_audit)
    try:
        with pytest.raises(RuntimeError, match='audit write failed'):
            await service.confirm(tmp_path/'fixture.docx','docx',['row_1'],owner_id=9)
    finally:
        event.remove(ImportRecord, 'before_insert', reject_audit)
    async with maker() as db:
        assert not (await db.execute(select(Question))).scalars().all()
        assert not (await db.execute(select(ImportRecord))).scalars().all()
    assert not list(uploads.rglob('*.png'))


def manual_request(**kwargs):
    return QuickImportRequest(questions=[{'index':1,'type':5,'token':'manual','content':'Manual',
        'content_full':'Manual','answer':'A'}], **kwargs)


@pytest.mark.asyncio
async def test_manual_audit_uses_request_digest_and_backup_id(text_draft_env, monkeypatch):
    from app.services import backup_service as backup_module
    body = manual_request(subject_id=1)
    monkeypatch.setattr(backup_module.backup_service,'create',AsyncMock(return_value=SimpleNamespace(id=71,path='private')))
    result = (await imports.quick_import(body,_owner())).data
    async with text_draft_env() as db:
        record = (await db.execute(select(ImportRecord))).scalar_one()
    assert (record.filename,record.source_kind,record.owner_id,record.backup_id) == ('手工快速录入','manual',9,71)
    assert record.source_digest == snapshot_digest(body.model_dump(mode='json'))
    assert record.errors == [] and record.duplicates_skipped == 0
    assert result.backup_id == 71 and 'backup_path' not in result.model_dump()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['manual','text','doc'])
async def test_all_text_doc_entries_require_configured_default_before_backup(
        smart_doc_env, monkeypatch, mode):
    from app.services import backup_service as backup_module
    # The document fixture provisions the same owner and destination for all entries.
    monkeypatch.setattr(settings,'IMPORT_DEFAULT_SUBJECT_ID',None)
    maker, _, prepare = smart_doc_env
    if mode == 'manual':
        action = imports.quick_import(manual_request(),_owner())
    elif mode == 'text':
        _, body = await _single_preview(monkeypatch)
        body.subject_id = None
        action = imports.smart_parse_confirm(body,_owner())
    else:
        await prepare('requires-subject',with_image=False)
        action = imports.smart_doc_confirm(imports.SmartDocConfirmRequest(session_id='requires-subject',selected_indices=[1]),_owner())
    with pytest.raises(BadRequestError,match='请选择'):
        await action
    backup_module.backup_service.create.assert_not_awaited()
    async with maker() as db:
        assert not (await db.execute(select(Question))).scalars().all()
        assert not (await db.execute(select(ImportRecord))).scalars().all()


@pytest.mark.asyncio
async def test_text_source_digest_and_retry_audit_are_stable(text_draft_env, monkeypatch):
    preview, body = await _single_preview(monkeypatch)
    body.questions[0].content_full = 'Edited content'
    first = (await imports.smart_parse_confirm(body,_owner())).data
    second = (await imports.smart_parse_confirm(body,_owner())).data
    assert first.model_dump() == second.model_dump()
    async with text_draft_env() as db:
        record = (await db.execute(select(ImportRecord))).scalar_one()
    assert (record.filename,record.owner_id,record.source_kind) == ('粘贴文本',9,'text')
    assert record.source_digest == hashlib.sha256('足够长的原始题目文本'.encode()).hexdigest()
    assert record.source_digest != snapshot_digest(body.model_dump(mode='json'))


@pytest.mark.asyncio
async def test_doc_upload_original_digest_survives_confirm_and_retry(smart_doc_env, monkeypatch):
    from app.services import smart_doc_parser as parser_module
    from app.services import smart_parse_service as parse_module
    maker, _, _ = smart_doc_env
    content = _valid_upload_bytes()
    parser = AsyncMock(return_value={'total_count':1,'questions':[{'index':1,'type':5,'content_full':'Source',
        'content':'Source','difficulty':3,'answer':'A','token':'doc_1','options':None,'explanation':None}],
        'image_urls':[],'image_count':0})
    monkeypatch.setattr(parse_module.smart_parse_service,'parse',parser)
    monkeypatch.setattr(parser_module.smart_doc_parser,'parse',lambda *_: {'session_id':'upload-audit',
        'text':'Source text sufficiently long','image_urls':[],'image_count':0})
    preview = (await imports.smart_doc_import(UploadFile(filename='真实卷.docx',file=io.BytesIO(content)),_owner())).data
    from tests.document_review_fixtures import reviewed_doc_body
    body = await reviewed_doc_body(preview['session_id'])
    first = (await imports.smart_doc_confirm(body,_owner())).data
    second = (await imports.smart_doc_confirm(body,_owner())).data
    assert first.model_dump() == second.model_dump()
    async with maker() as db:
        record = (await db.execute(select(ImportRecord))).scalar_one()
        draft = await db.get(SmartDocSession,preview['session_id'])
    assert (record.filename,record.source_kind,record.owner_id) == ('真实卷.docx','file',9)
    assert record.source_digest == draft.source_digest == hashlib.sha256(content).hexdigest()


@pytest.mark.asyncio
async def test_legacy_doc_marks_snapshot_instead_of_claiming_original_source(smart_doc_env):
    maker, _, prepare = smart_doc_env
    await prepare('legacy-audit',with_image=False)
    await imports.smart_doc_confirm(imports.SmartDocConfirmRequest(session_id='legacy-audit',selected_indices=[1],subject_id=1),_owner())
    async with maker() as db:
        record = (await db.execute(select(ImportRecord))).scalar_one()
        draft = await db.get(SmartDocSession,'legacy-audit')
    assert record.source_kind == 'draft_snapshot'
    assert record.format == 'unknown'
    assert record.source_digest == snapshot_digest(draft.questions)


def test_historical_audit_unknown_fields_are_not_fabricated():
    from datetime import datetime
    history = ImportHistoryItem.model_validate(ImportRecord(id=1,filename='old',format='csv',
        total_count=3,success_count=2,fail_count=1,backup_path='private',created_at=datetime.now()))
    assert history.owner_id is history.source_digest is history.errors is history.duplicates_skipped is None
    assert 'backup_path' not in history.model_dump()
    from app.services.import_audit import record_result
    from app.schemas.import_schema import ImportResultResponse
    replay = ImportResultResponse(**record_result(ImportRecord(id=1,filename='old',format='unknown',
        total_count=3,success_count=2,fail_count=1,backup_path='private')))
    assert replay.duplicates_skipped is replay.errors is None


@pytest.mark.asyncio
async def test_history_equal_timestamps_have_stable_id_order(import_env):
    from datetime import datetime
    service, maker, _, _, _ = import_env
    async with maker.begin() as db:
        db.add_all([ImportRecord(id=index,filename=f'{index}.csv',format='csv',total_count=0,
            success_count=0,fail_count=0,created_at=datetime(2026,10,12)) for index in range(1,53)])
    records = await service.get_history()
    assert [record.id for record in records] == list(range(52,2,-1))


@pytest.mark.asyncio
async def test_target_validation_does_not_load_associated_question_collections(text_draft_env):
    from app.models.tag import Tag
    from app.services.import_commit import resolve_import_targets
    async with text_draft_env.begin() as db:
        db.add(Question(type=5,subject_id=1,content='Existing',answer='A',tags=[await db.get(Tag,3)]))
    statements = []
    def capture(_connection,_cursor,statement,*_):
        statements.append(statement)
    engine = text_draft_env.kw['bind'].sync_engine
    event.listen(engine,'before_cursor_execute',capture)
    try:
        async with text_draft_env() as db:
            subject, tags = await resolve_import_targets(db,1,[3])
            assert subject == 1 and [tag.id for tag in tags] == [3]
    finally:
        event.remove(engine,'before_cursor_execute',capture)
    assert not any('questions' in statement.lower() for statement in statements)


@pytest.mark.asyncio
@pytest.mark.parametrize('source_subject',[True,1.5,'unknown',0,-1])
async def test_invalid_json_source_subject_cannot_silently_use_default(import_env,tmp_path,source_subject):
    import app.services.import_service as service_module
    service, maker, _, _, _ = import_env
    source = tmp_path/'bad-subject.json'
    source.write_text(json.dumps([{'type':5,'content':'Source','answer':'A','subject_id':source_subject}]),encoding='utf-8')
    preview = await service.preview(source,'json')
    assert preview['parse_error_count'] == 1
    with pytest.raises(BadRequestError):
        await service.confirm(source,'json',['row_1'])
    service_module.backup_service.create.assert_not_awaited()
    async with maker() as db:
        assert not (await db.execute(select(Question))).scalars().all()
