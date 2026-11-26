"""IMP-16: malformed requests must fail before any import side effect."""
from unittest.mock import AsyncMock

import pytest

from app.api import imports


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [('selected_tokens', '"row_2"'), ('selected_tokens', '{"row_2":true}'),
    ('selected_tokens', '[true]'), ('selected_tokens', '["row_2","row_2"]'),
    ('tag_ids', '"1"'), ('tag_ids', '[true]'), ('tag_ids', '["1"]'), ('subject_id', '0')])
async def test_malformed_file_form_is_4xx_before_service(client, auth_headers, monkeypatch, field, value):
    confirm = AsyncMock(return_value={'import_id': 1, 'filename': 'source.csv', 'format': 'csv',
        'total': 1, 'success': 1, 'fail': 0})
    monkeypatch.setattr(imports.import_service, 'confirm', confirm)
    data = {'selected_tokens': '["row_2"]', 'tag_ids': '[]', 'subject_id': '1',
            'format': 'csv', 'source_fingerprint': 'a' * 64, field: value}
    response = await client.post('/api/imports/confirm', headers=auth_headers, data=data,
        files={'file': ('source.csv', b'content,answer\nQuestion,Answer\n', 'text/csv')})
    assert 400 <= response.status_code < 500, response.text
    confirm.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['quick-import','smart-parse/confirm','smart-doc/confirm'])
@pytest.mark.parametrize('field,value', [('subject_id',True), ('subject_id','1'),
    ('subject_id',-1), ('tag_ids','1'), ('tag_ids',[True]), ('tag_ids',[1,1])])
async def test_json_entries_reject_coerced_targets(client, auth_headers, monkeypatch, entry, field, value):
    import app.database as database
    factory = AsyncMock(side_effect=AssertionError('invalid contract reached persistence'))
    monkeypatch.setattr(database,'async_session_factory',factory)
    body = {'subject_id':1,'tag_ids':[], 'draft_id':'a'*32,'version':1,
        'session_id':'a'*12,'selected_indices':[1],
        'questions':[{'index':1,'type':5,'token':'manual','content':'Valid','content_full':'Valid','answer':'A'}],
        field:value}
    response = await client.post('/api/imports/'+entry,json=body,headers=auth_headers)
    assert response.status_code == 422, response.text
    factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('entry,field,value', [('smart-doc/confirm','selected_indices',[True]),
    ('smart-doc/confirm','selected_indices',['1']), ('smart-doc/confirm','selected_indices',[]),
    ('smart-parse/confirm','version',True), ('smart-parse/confirm','version','1')])
async def test_invalid_indices_versions_rejected_at_http_boundary(client, auth_headers, entry, field, value):
    body = {'subject_id':1,'tag_ids':[],'draft_id':'a'*32,'version':1,'session_id':'a'*12,
        'selected_indices':[1],'questions':[{'index':1,'type':5,'token':'x','content':'Valid','answer':'A'}],field:value}
    response = await client.post('/api/imports/'+entry,json=body,headers=auth_headers)
    assert response.status_code == 422, response.text
