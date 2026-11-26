"""UI-08: real query/filter membership and ordinary export reconciliation."""
import pytest
from sqlalchemy import delete
from app.api import semantic_search as api
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from app.schemas.export_task import ExportSelection
from app.services.embedding_service import EmbeddingService
from app.services.export_tasks.selection import resolve_export_ids
from tests.test_ai_analysis_contract import ai_db
from tests.export_task_support import export_db
from tests.test_export_task_api import task_client, headers, body, completed
from tests.test_embedding_search import vectors


@pytest.fixture
async def corpus(ai_db, monkeypatch):
    client, maker, ids, _ = ai_db
    service = EmbeddingService()
    service._api_key = ''
    monkeypatch.setattr(api, 'embedding_service', service)
    monkeypatch.setattr(api, 'async_session_factory', maker)
    async with maker() as db:
        await db.execute(delete(Question))
        other = Subject(name='other')
        a, b = Tag(name='A'), Tag(name='B')
        db.add_all([other, a, b]); await db.flush()
        rows = []
        for number in range(1, 126):
            row = Question(subject_id=ids['subject'] if number <= 120 else other.id,
                type=3 if number % 2 else 1, content=f'needle row {number}',
                options=None if number % 2 else ['a', 'b'],
                answer=None if number % 3 == 0 else False if number % 2 else 'A',
                difficulty=number % 5 + 1, images=[], tags=[a if number % 2 else b])
            db.add(row); rows.append(row)
        await db.flush()
        expected = [{'id': q.id, 'subject_id': q.subject_id, 'type': q.type, 'difficulty': q.difficulty,
                     'answer_status': q.answer_status, 'tag_ids': [t.id for t in q.tags]} for q in rows]
        await db.commit()
    return client, maker, ids['subject'], [a.id, b.id], expected


@pytest.mark.parametrize('filters', [
    {'difficulty': [1, 3]}, {'tag_ids': 'a'}, {'answer_status': 'unknown'},
    {'difficulty': [2, 4], 'tag_ids': 'b', 'answer_status': 'confirmed', 'type': 1},
    {'difficulty': [], 'tag_ids': []}, {'difficulty': 3},
])
async def test_semantic_candidates_use_shared_filter_contract(corpus, filters):
    client, maker, subject, tags, rows = corpus
    filters = dict(filters)
    if isinstance(filters.get('tag_ids'), str): filters['tag_ids'] = [tags[0 if filters['tag_ids'] == 'a' else 1]]
    filters['subject_id'] = subject
    response = await client.post('/api/semantic-search/', json={'query': 'needle', 'top_k': 100, **filters})
    assert response.status_code == 200, response.text
    matching = [row for row in rows if row['subject_id'] == subject
        and (not filters.get('type') or row['type'] == filters['type'])
        and (not filters.get('difficulty') or row['difficulty'] in
             (filters['difficulty'] if isinstance(filters['difficulty'], list) else [filters['difficulty']]))
        and (not filters.get('tag_ids') or set(row['tag_ids']) & set(filters['tag_ids']))
        and (not filters.get('answer_status') or row['answer_status'] == filters['answer_status'])]
    expected = sorted([row['id'] for row in matching], reverse=True)[:100]
    result = response.json()['data']
    assert [row['question_id'] for row in result] == expected
    for row in result:
        source = next(source for source in rows if source['id'] == row['question_id'])
        assert row['answer_status'] == source['answer_status']
        assert row['subject_id'] == source['subject_id']
        assert [tag['id'] for tag in row['tags']] == source['tag_ids']
    async with maker() as db:
        exported = await resolve_export_ids(db, ExportSelection(scope='selected', question_ids=expected), 1000)
    assert set(exported) == set(expected)


@pytest.mark.parametrize('filters', [
    {'difficulty': [True]}, {'difficulty': ['3']}, {'difficulty': [6]}, {'difficulty': [1] * 6},
    {'tag_ids': [False]}, {'tag_ids': ['1']}, {'tag_ids': [0]}, {'tag_ids': [2**63]},
    {'tag_ids': list(range(1, 102))}, {'answer_status': 'maybe'}, {'answer_status': True},
])
async def test_semantic_extra_filters_are_strict(corpus, filters):
    client, *_ = corpus
    response = await client.post('/api/semantic-search/', json={'query': 'needle', **filters})
    assert response.status_code == 422, response.text


async def test_fixed_semantic_ids_do_not_gain_later_matches_or_lose_deleted_silently(corpus):
    client, maker, _, _, _ = corpus
    response = await client.post('/api/semantic-search/', json={'query': 'needle', 'top_k': 100})
    assert response.status_code == 200, response.text
    ids = [row['question_id'] for row in response.json()['data']]
    assert len(ids) == 100 and len(set(ids)) == 100
    selection = ExportSelection(scope='selected', question_ids=ids)
    async with maker() as db:
        await db.execute(delete(Question).where(Question.id == ids[-1])); await db.commit()
    from app.exceptions import ValidationError
    async with maker() as db:
        with pytest.raises(ValidationError, match='不存在'):
            await resolve_export_ids(db, selection, 1000)


async def test_semantic_membership_equals_preview_task_and_actual_json_download(task_client, export_db, monkeypatch):
    import app.database as database
    service = EmbeddingService(); service._api_key = ''
    monkeypatch.setattr(api, 'embedding_service', service)
    monkeypatch.setattr(api, 'async_session_factory', export_db.factory)
    monkeypatch.setattr(database, 'async_session_factory', export_db.factory)
    response = await task_client.post('/api/semantic-search/', headers=headers(),
        json={'query': '测试题', 'top_k': 100, 'difficulty': [3], 'answer_status': 'confirmed'})
    assert response.status_code == 200, response.text
    ids = [row['question_id'] for row in response.json()['data']]
    assert len(ids) == 100
    selection = {'scope': 'selected', 'question_ids': ids}
    preview = await task_client.post('/api/exports/preview-count', json=selection, headers=headers())
    assert preview.status_code == 200 and preview.json()['data']['count'] == 100
    # The corpus gains a higher-ID match after search; the frozen IDs cannot grow.
    async with export_db.factory.begin() as db:
        db.add(Question(id=1001, type=1, subject_id=1, difficulty=3, content='测试题 later',
                        answer='A', options=['甲', '乙'], images=[]))
    created = await task_client.post('/api/exports/tasks', json=body(selection=selection), headers=headers())
    assert created.status_code == 202, created.text
    task = await completed(task_client, created.json()['data']['id'])
    assert task['total_count'] == task['processed_count'] == 100
    download = await task_client.get(f"/api/exports/tasks/{task['id']}/download", headers=headers())
    assert download.status_code == 200, download.text
    exported = download.json()
    assert [row['id'] for row in exported] == sorted(ids)
    assert {row['id'] for row in exported} == set(ids)
    assert 1001 not in {row['id'] for row in exported}
    assert all(row['content'].startswith('测试题 ') for row in exported)
    async with export_db.factory.begin() as db:
        await db.execute(delete(Question).where(Question.id == ids[0]))
    rejected = await task_client.post('/api/exports/tasks', json=body(selection=selection), headers=headers())
    assert rejected.status_code == 422, rejected.text
    assert '不存在' in rejected.json()['msg']


async def test_vector_query_filters_candidates_without_literal_query_predicate(vectors):
    client, maker, ids, service, calls, state = vectors
    async with maker() as db:
        tag = Tag(name='vector-only')
        row = await db.get(Question, ids['qids'][0])
        row.tags = [tag]
        await db.commit()
    response = await client.post('/api/semantic-search/', json={'query': 'unmatched intention',
        'top_k': 100, 'difficulty': [3, 4], 'tag_ids': [tag.id], 'answer_status': 'confirmed'})
    assert response.status_code == 200, response.text
    assert response.json()['msg'] == '语义向量搜索'
    result = response.json()['data']
    assert [row['question_id'] for row in result] == [ids['qids'][0]]
    assert result[0]['tags'] == [{'id': tag.id, 'name': 'vector-only'}]
    assert len(calls) == 2
