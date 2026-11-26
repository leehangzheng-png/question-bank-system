"""Shared bank: only administrators may maintain its content."""
import pytest
from app.models.user import User
from app.services.auth_service import create_access_token
from tests.conftest import create_test_subject, create_test_question, create_test_tag
from tests.image_fixtures import make_image


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', ['/api', '/api/v1'])
@pytest.mark.parametrize('role', ['user', 'editor'])
@pytest.mark.parametrize('operation', ['create', 'update', 'delete', 'batch-delete',
    'subject-create', 'subject-update', 'subject-delete', 'subject-reorder',
    'tag-create', 'tag-update', 'tag-delete', 'upload', 'delete-image',
    'import-preview', 'import-confirm', 'smart-parse', 'quick-import', 'smart-doc-upload','draft-create','draft-renew','draft-cancel','draft-upload'])
async def test_nonadministrator_cannot_mutate_shared_bank_even_with_forged_admin_claim(
        client, auth_headers, db_session, role, operation, prefix):
    subject = await create_test_subject(client, headers=auth_headers)
    original = await create_test_question(client, subject['id'], headers=auth_headers)
    tag = await create_test_tag(client, headers=auth_headers)
    user = User(username='ordinary-' + role, password_hash='unused-test-only', role=role)
    db_session.add(user)
    await db_session.flush()
    # Authorization uses the database role, never this spoofed JWT role.
    token = create_access_token({'sub': user.username, 'role': 'admin'})
    headers = {'Authorization': f'Bearer {token}'}
    qid, sid, tid = original['id'], subject['id'], tag['id']
    identifier='a'*32
    requests = {
        'draft-create':('POST','/api/images/drafts',{'question_id':qid}),
        'draft-renew':('POST',f'/api/images/drafts/{identifier}/renew',{}),
        'draft-cancel':('DELETE',f'/api/images/drafts/{identifier}',None),
        'create': ('POST', '/api/questions/', {'type': 3, 'subject_id': sid, 'content': '非法新题', 'answer': True}),
        'update': ('PUT', f'/api/questions/{qid}', {'content': '非法修改'}),
        'delete': ('DELETE', f'/api/questions/{qid}', None),
        'batch-delete': ('POST', '/api/questions/batch-delete', {'ids': [qid]}),
        'subject-create': ('POST', '/api/subjects/', {'name': '非法科目'}),
        'subject-update': ('PUT', f'/api/subjects/{sid}', {'name': '非法修改科目'}),
        'subject-delete': ('DELETE', f'/api/subjects/{sid}', None),
        'subject-reorder': ('PUT', f'/api/subjects/{sid}/move', None),
        'tag-create': ('POST', '/api/tags/', {'name': '非法标签'}),
        'tag-update': ('PUT', f'/api/tags/{tid}', {'name': '非法标签修改'}),
        'tag-delete': ('DELETE', f'/api/tags/{tid}', None),
        'delete-image': ('DELETE', f'/api/images/{qid}/missing.png', None),
        'smart-parse': ('POST', '/api/imports/smart-parse', {'text': '普通用户不能开启导入解析' * 3}),
        'quick-import': ('POST', '/api/imports/quick-import', {'questions': []}),
    }
    if operation in requests:
        method, url, payload = requests[operation]
        response = await client.request(method, url.replace('/api',prefix,1), headers=headers, json=payload)
    elif operation in ('upload','draft-upload'):
        url=f'{prefix}/images/upload/{qid}' if operation=='upload' else f'{prefix}/images/drafts/{identifier}/upload'
        response = await client.post(url, headers=headers,
            files={'file': ('image.png', make_image(), 'image/png')})
    else:
        url = {'import-preview': '/api/imports/preview', 'import-confirm': '/api/imports/confirm',
            'smart-doc-upload': '/api/imports/smart-doc'}[operation]
        response = await client.post(url.replace('/api',prefix,1), headers=headers,
            files={'file': ('not-supported.bin', b'not a supported import', 'application/octet-stream')})
    assert response.status_code == 403, (operation, response.text)
    assert (await client.get(f'/api/questions/{qid}')).json()['data'] == original
    assert (await client.get('/api/questions/')).json()['data']['total'] == 1
    assert (await client.get(f'/api/subjects/{sid}')).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', ['/api', '/api/v1'])
async def test_read_only_user_keeps_browse_practice_and_own_paper_capabilities(client, auth_headers, db_session, prefix):
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(client, subject['id'], headers=auth_headers)
    user = User(username='reader', password_hash='unused-test-only', role='user')
    db_session.add(user)
    await db_session.flush()
    headers = {'Authorization': 'Bearer ' + create_access_token({'sub': user.username, 'role': 'user'})}
    assert (await client.get(prefix+'/questions/', headers=headers)).status_code == 200
    assert (await client.get(f"{prefix}/questions/{question['id']}", headers=headers)).status_code == 200
    practice = await client.post(prefix+'/practice/start', headers=headers,
        json={'mode': 'sequential', 'filters': {'subject_id': subject['id'], 'count': 1}})
    assert practice.status_code == 200, practice.text
    paper = await client.post(prefix+'/papers/', headers=headers, json={'title': '自己的试卷'})
    assert paper.status_code == 200, paper.text


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix',['/api','/api/v1'])
@pytest.mark.parametrize('operation',['question','subject','tag','draft','upload','import'])
async def test_anonymous_bank_writes_require_authentication(client,auth_headers,operation,prefix):
    subject=await create_test_subject(client,headers=auth_headers)
    question=await create_test_question(client,subject['id'],headers=auth_headers)
    requests={
        'question':('/questions/',{'type':3,'subject_id':subject['id'],'content':'匿名题目','answer':True}),
        'subject':('/subjects/',{'name':'匿名科目'}),
        'tag':('/tags/',{'name':'匿名标签'}),
        'draft':('/images/drafts',{'question_id':question['id']}),
    }
    if operation in requests:
        url,body=requests[operation]
        response=await client.post(prefix+url,json=body)
    else:
        url=f"/images/upload/{question['id']}" if operation=='upload' else '/imports/preview'
        response=await client.post(prefix+url,files={'file':('test.png',make_image(),'image/png')})
    assert response.status_code==401,response.text
