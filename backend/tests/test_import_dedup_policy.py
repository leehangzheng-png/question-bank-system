"""IMP-07 explicit scope/policy and selected-row semantics."""
import copy
import pytest
from sqlalchemy import select, update
from app.models.question import Question
from app.models.subject import Subject
from app.services.parsers.base_parser import ParsedQuestion
from tests.test_import_image_dedup import import_env, _row, PNG_A, PNG_B


@pytest.mark.parametrize('scope,policy,expected', [
    ('global', 'skip', (0, 1)), ('subject', 'skip', (1, 0)),
    ('global', 'keep', (1, 0)), ('subject', 'keep', (1, 0)),
])
async def test_cross_subject_policy_matches_preview_and_confirmation(import_env, tmp_path, scope, policy, expected):
    service, maker, _, set_questions = import_env
    async with maker.begin() as db: db.add(Subject(id=2, name='Second'))
    set_questions([_row(1, [PNG_A])])
    assert (await service.confirm(tmp_path/'source.docx', 'docx', ['row_1']))['success'] == 1
    preview = await service.preview(tmp_path/'second.docx', 'docx', subject_id=2, dedup_scope=scope, duplicate_policy=policy)
    assert preview['items'][0]['is_duplicate'] is (scope == 'global')
    result = await service.confirm(tmp_path/'second.docx', 'docx', ['row_1'], subject_id=2,
        dedup_scope=scope, duplicate_policy=policy, expected_source_fingerprint=preview['source_fingerprint'])
    assert (result['success'], result['duplicates_skipped']) == expected


@pytest.mark.parametrize('scope', ['global', 'subject'])
async def test_file_duplicates_are_marked_but_only_selected_rows_compete(import_env, tmp_path, scope):
    service, maker, _, set_questions = import_env
    first, second = _row(1, [PNG_A]), _row(2, [PNG_A])
    set_questions([first, second])
    preview = await service.preview(tmp_path/'source.docx', 'docx', dedup_scope=scope)
    assert [row['is_duplicate'] for row in preview['items']] == [False, True]
    assert preview['items'][1]['duplicate_of_row'] == 1
    result = await service.confirm(tmp_path/'source.docx', 'docx', ['row_2'], dedup_scope=scope)
    assert (result['success'], result['duplicates_skipped']) == (1, 0)


@pytest.mark.parametrize('policy,expected', [('skip', (1, 1)), ('keep', (2, 0))])
async def test_selected_duplicates_obey_explicit_policy(import_env, tmp_path, policy, expected):
    service, maker, _, set_questions = import_env
    set_questions([_row(1, [PNG_A]), _row(2, [PNG_A])])
    result = await service.confirm(tmp_path/'source.docx', 'docx', ['row_1', 'row_2'], duplicate_policy=policy)
    assert (result['success'], result['duplicates_skipped']) == expected


@pytest.mark.parametrize('change', ['scope', 'policy', 'subject'])
async def test_preview_fingerprint_binds_decisions_that_affect_dedup(import_env, tmp_path, change):
    service, maker, _, set_questions = import_env
    async with maker.begin() as db: db.add(Subject(id=2, name='Second'))
    set_questions([_row(1, [PNG_A])])
    options = {'dedup_scope': 'subject', 'duplicate_policy': 'skip', 'subject_id': 1}
    preview = await service.preview(tmp_path/'source.docx', 'docx', **options)
    options[{'scope': 'dedup_scope', 'policy': 'duplicate_policy', 'subject': 'subject_id'}[change]] = {
        'scope': 'global', 'policy': 'keep', 'subject': 2}[change]
    from app.exceptions import BadRequestError
    with pytest.raises(BadRequestError, match='不一致'):
        await service.confirm(tmp_path/'source.docx', 'docx', ['row_1'],
            expected_source_fingerprint=preview['source_fingerprint'], **options)
    async with maker() as db: assert list((await db.execute(select(Question))).scalars()) == []


async def test_global_preview_allows_target_override_without_changing_membership(import_env, tmp_path):
    service, maker, _, set_questions = import_env
    async with maker.begin() as db: db.add(Subject(id=2, name='Second'))
    set_questions([_row(1, [])]); set_questions([ParsedQuestion(type=5, subject_id=1, row_index=1, content='plain', answer='answer')])
    preview = await service.preview(tmp_path/'source.docx', 'docx')
    result = await service.confirm(tmp_path/'source.docx', 'docx', ['row_1'], subject_id=2,
        expected_source_fingerprint=preview['source_fingerprint'])
    assert result['success'] == 1


@pytest.mark.parametrize('field,value', [('dedup_scope', 'other'), ('dedup_scope', True),
    ('duplicate_policy', 'other'), ('duplicate_policy', False)])
async def test_invalid_policy_rejected_before_backup(import_env, tmp_path, field, value):
    service, *_ = import_env
    from app.exceptions import BadRequestError
    with pytest.raises(BadRequestError):
        await service.confirm(tmp_path/'source.docx', 'docx', ['row_1'], **{field: value})


async def test_same_subject_batch_scope_does_not_merge_source_subjects(import_env, tmp_path):
    service, maker, _, set_questions = import_env
    async with maker.begin() as db: db.add(Subject(id=2, name='Second'))
    a, b = _row(1, [PNG_A]), _row(2, [PNG_A]); b.subject_id = 2
    set_questions([a, b])
    preview = await service.preview(tmp_path/'source.docx', 'docx', dedup_scope='subject')
    assert preview['duplicate_count'] == 0
    result = await service.confirm(tmp_path/'source.docx', 'docx', ['row_1', 'row_2'], dedup_scope='subject')
    assert (result['success'], result['duplicates_skipped']) == (2, 0)


@pytest.mark.parametrize('scope,policy', [('global','skip'),('subject','keep')])
async def test_http_preview_and_multipart_confirmation_preserve_policy(client, auth_headers, import_env, monkeypatch, scope, policy):
    import json
    from app.api import imports as api
    from app.models.user import User
    from app.services.parsers.base_parser import ParseResult
    service, maker, _, set_questions = import_env
    async with maker.begin() as db:
        db.add(User(id=1, username='testadmin', password_hash='fixture', role='admin'))
    q1 = ParsedQuestion(type=5, subject_id=1, row_index=1, content='plain', answer='answer')
    q2 = copy.deepcopy(q1); q2.row_index = 2
    monkeypatch.setattr(api, 'import_service', service)
    monkeypatch.setattr(service, '_parse_file', lambda *args: ParseResult(questions=[q1,q2]))
    files = {'file': ('questions.json', json.dumps([{'content':'plain','answer':'answer','type':5}]).encode(), 'application/json')}
    preview = await client.post('/api/imports/preview', files=files, params={'dedup_scope':scope,'duplicate_policy':policy,'subject_id':1}, headers=auth_headers)
    assert preview.status_code == 200, preview.text
    payload = preview.json()['data']
    assert payload['dedup_scope'] == scope and payload['duplicate_policy'] == policy
    assert payload['items'][1]['duplicate_of_row'] == 1
    result = await client.post('/api/imports/confirm', files=files, data={'selected_tokens':'["row_1","row_2"]',
        'subject_id':'1','dedup_scope':scope,'duplicate_policy':policy,'source_fingerprint':payload['source_fingerprint']}, headers=auth_headers)
    assert result.status_code == 200, result.text
    assert result.json()['data']['success'] == (1 if policy=='skip' else 2)


async def test_historical_canonical_hash_matches_without_rewriting_raw_answer(import_env, tmp_path):
    service, maker, _, set_questions = import_env
    from app.services.question_fingerprint import canonical_base_hash
    async with maker.begin() as db:
        db.add(Question(type=3,subject_id=1,content='legacy',answer=False,images=[]))
    async with maker.begin() as db:
        await db.execute(update(Question).values(answer='错',content_hash=canonical_base_hash('legacy',3,None,'错')))
    set_questions([ParsedQuestion(type=3,subject_id=1,row_index=1,content='legacy',answer=False)])
    preview=await service.preview(tmp_path/'source.docx','docx')
    assert preview['duplicate_count']==1
    result=await service.confirm(tmp_path/'source.docx','docx',['row_1'])
    assert result['duplicates_skipped']==1
    async with maker() as db: assert (await db.scalar(select(Question))).answer=='错'
