"""合并历史分页，以及旧台账不能承诺完整恢复的边界。"""
from datetime import datetime
import json

import pytest

from app.models.tag_merge import TagMergeLog
from tests.conftest import create_test_question, create_test_subject


@pytest.mark.asyncio
async def test_merge_history_paginates_with_stable_time_and_id_order(client, auth_headers, db_session):
    for log_id in [*range(1, 26), 30]:
        db_session.add(TagMergeLog(
            id=log_id, source_tag_id=100 + log_id, source_name=f'来源{log_id}',
            target_tag_id=200, target_name='目标',
            created_at=datetime(2026, 11, 18 if log_id == 30 else 19),
        ))
    await db_session.flush()

    first = await client.get('/api/tags/merges', headers=auth_headers)
    assert first.status_code == 200
    assert isinstance(first.json()['data'], list), '旧 API 仍返回列表'
    assert [row['id'] for row in first.json()['data']] == list(range(25, 5, -1))
    second = await client.get('/api/tags/merges?limit=20&offset=20', headers=auth_headers)
    assert [row['id'] for row in second.json()['data']] == [5, 4, 3, 2, 1, 30]
    empty = await client.get('/api/tags/merges?offset=26', headers=auth_headers)
    assert empty.json()['data'] == []


@pytest.mark.asyncio
async def test_merge_history_rejects_negative_offset(client, auth_headers):
    response = await client.get('/api/tags/merges?offset=-1', headers=auth_headers)
    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(('source_ids', 'moved_ids', 'scope', 'count'), [
    ([], [1], 'recorded_only', 1),
    ([], [], 'recorded_only', 0),  # 旧的全交集操作也会是 0；不能据此判断原来无题。
    ([1, 2], [1], 'source_snapshot', 2),
    ([2], [], 'source_snapshot', 1),
])
async def test_merge_history_exposes_restore_boundary(
    client, auth_headers, db_session, source_ids, moved_ids, scope, count,
):
    db_session.add(TagMergeLog(source_tag_id=99, source_name='历史源', target_tag_id=100,
        target_name='历史目标', source_question_ids=json.dumps(source_ids),
        question_ids=json.dumps(moved_ids), moved_count=len(moved_ids)))
    await db_session.flush()
    row = (await client.get('/api/tags/merges', headers=auth_headers)).json()['data'][0]
    assert row.get('restore_scope') == scope
    assert row.get('restore_count') == count


@pytest.mark.asyncio
async def test_legacy_undo_reports_partial_restore_without_claiming_missing_overlap(
    client, auth_headers, db_session,
):
    subject = await create_test_subject(client, name='历史恢复科目', headers=auth_headers)
    question = await create_test_question(client, subject_id=subject['id'], headers=auth_headers)
    log = TagMergeLog(source_tag_id=99, source_name='历史恢复标签', target_tag_id=100,
        target_name='历史目标', source_question_ids='[]',
        question_ids=json.dumps([question['id'], 999999]), moved_count=2)
    db_session.add(log)
    await db_session.flush()
    response = await client.post(f'/api/tags/merges/{log.id}/undo', headers=auth_headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['data']['restored'] == 1
    assert result['data']['log'].get('restore_scope') == 'recorded_only'
    assert '仅恢复已记录' in result['msg']
