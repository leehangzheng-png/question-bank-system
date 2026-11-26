"""收藏夹筛选：列表、导出数量预览、练习抽题都只认当前用户的收藏夹。"""
from datetime import datetime
import pytest

from app.models.favorite import FavoriteFolder, FavoriteItem
from sqlalchemy import select

from app.models.user import User
from app.services.auth_service import hash_password
from tests.conftest import TEST_USERNAME
from app.services.export_tasks.selection import resolve_export_ids
from app.schemas.export_task import ExportSelection
from app.schemas.question_filter import QuestionFilter
from tests.conftest import create_test_question, create_test_subject


async def _folder(client, headers, name):
    resp = await client.post('/api/favorites/folders', json={'name': name}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()['data']


async def _favorite(client, headers, folder_id, question_id):
    resp = await client.post('/api/favorites/items',
                             json={'folder_id': folder_id, 'question_id': question_id}, headers=headers)
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_list_filters_by_own_favorite_folder(client, auth_headers):
    subject = await create_test_subject(client, name='收藏筛选科目', headers=auth_headers)
    questions = [await create_test_question(client, subject['id'], content=f'收藏筛选题 {i}', headers=auth_headers)
                 for i in range(3)]
    folder_a = await _folder(client, auth_headers, '夹A')
    folder_b = await _folder(client, auth_headers, '夹B')
    await _favorite(client, auth_headers, folder_a['id'], questions[0]['id'])
    await _favorite(client, auth_headers, folder_a['id'], questions[1]['id'])
    await _favorite(client, auth_headers, folder_b['id'], questions[2]['id'])

    one = (await client.get(f"/api/questions/?favorite_folder_id={folder_a['id']}&page_size=50",
                            headers=auth_headers)).json()['data']
    assert one['total'] == 2
    assert {row['id'] for row in one['items']} == {questions[0]['id'], questions[1]['id']}

    both = (await client.get(f"/api/questions/?favorite_folder_id={folder_a['id']},{folder_b['id']}&page_size=50",
                             headers=auth_headers)).json()['data']
    assert both['total'] == 3


@pytest.mark.asyncio
async def test_other_users_folder_returns_nothing(client, auth_headers, db_session):
    subject = await create_test_subject(client, name='他人收藏科目', headers=auth_headers)
    question = await create_test_question(client, subject['id'], content='他人的收藏题', headers=auth_headers)
    other = User(username='fav-other', password_hash=hash_password('other-pass-123456'), role='user')
    db_session.add(other)
    await db_session.flush()
    folder = FavoriteFolder(user_id=other.id, name='别人的夹', sort=0)
    db_session.add(folder)
    await db_session.flush()
    db_session.add(FavoriteItem(folder_id=folder.id, question_id=question['id']))
    await db_session.flush()

    result = (await client.get(f"/api/questions/?favorite_folder_id={folder.id}&page_size=50",
                               headers=auth_headers)).json()['data']
    assert result['total'] == 0, '不能通过收藏夹筛选读到别人的收藏'


@pytest.mark.asyncio
async def test_export_preview_and_membership_use_the_same_filter(client, auth_headers, db_session):
    subject = await create_test_subject(client, name='收藏导出科目', headers=auth_headers)
    questions = [await create_test_question(client, subject['id'], content=f'收藏导出题 {i}', headers=auth_headers)
                 for i in range(3)]
    folder = await _folder(client, auth_headers, '导出夹')
    for question in questions[:2]:
        await _favorite(client, auth_headers, folder['id'], question['id'])

    selection = ExportSelection(scope='filtered', filters=QuestionFilter(favorite_folder_ids=[folder['id']]))
    preview = await client.post('/api/exports/preview-count',
                                json={'scope': 'filtered',
                                      'filters': {'favorite_folder_ids': [folder['id']]}},
                                headers=auth_headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()['data']['count'] == 2

    user_id = await db_session.scalar(select(User.id).where(User.username == TEST_USERNAME))
    ids = await resolve_export_ids(db_session, selection, 500, user_id)
    assert set(ids) == {questions[0]['id'], questions[1]['id']}


@pytest.mark.asyncio
async def test_practice_picks_only_favorited_confirmed_questions(client, auth_headers):
    subject = await create_test_subject(client, name='收藏练习科目', headers=auth_headers)
    picked = [await create_test_question(client, subject['id'], content=f'收藏练习题 {i}', headers=auth_headers)
              for i in range(2)]
    other = await create_test_question(client, subject['id'], content='未收藏的题', headers=auth_headers)
    folder = await _folder(client, auth_headers, '练习夹')
    for question in picked:
        await _favorite(client, auth_headers, folder['id'], question['id'])

    started = await client.post('/api/practice/start', headers=auth_headers,
                                json={'mode': 'random',
                                      'filters': {'favorite_folder_ids': [folder['id']], 'count': 10}})
    assert started.status_code == 200, started.text
    session = started.json()['data']['session']
    assert session['total_questions'] == 2

    empty = await client.post('/api/practice/start', headers=auth_headers,
                              json={'mode': 'random',
                                    'filters': {'favorite_folder_ids': [999999], 'count': 10}})
    assert empty.status_code in (400, 404, 422), empty.text
