"""EXP-04: public list, preview and downloaded membership share one filter."""
import pytest
import asyncio
from datetime import datetime
from sqlalchemy import update, delete
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from tests.export_task_support import export_db
from tests.test_export_task_api import task_client, headers, body


@pytest.mark.asyncio
async def test_empty_difficulty_means_no_filter_for_list_and_export_preview(task_client):
    listed = await task_client.get('/api/v1/questions/', params={'difficulty': ''}, headers=headers())
    preview = await task_client.post('/api/v1/exports/preview-count', headers=headers(),
        json={'scope': 'filtered', 'filters': {'difficulty': [], 'tag_ids': []}})
    assert listed.status_code == preview.status_code == 200
    assert listed.json()['data']['total'] == preview.json()['data']['count'] == 501


@pytest.mark.asyncio
@pytest.mark.parametrize(('query', 'filters'), [
    ({'difficulty': '6'}, {'difficulty': [6]}),
    ({'difficulty': '0'}, {'difficulty': [0]}),
    ({'difficulty': '-1'}, {'difficulty': [-1]}),
    ({'tag_id': '0'}, {'tag_ids': [0]}),
    ({'subject_id': '-1'}, {'subject_id': -1}),
    ({'keyword': 'x' * 2001}, {'keyword': 'x' * 2001}),
    ({'diffficulty': '1'}, {'diffficulty': 1}),
])
async def test_list_and_export_reject_invalid_or_unknown_filters(task_client, query, filters):
    listed = await task_client.get('/api/v1/questions/', params=query, headers=headers())
    preview = await task_client.post('/api/v1/exports/preview-count', headers=headers(),
        json={'scope': 'filtered', 'filters': filters})
    assert listed.status_code == preview.status_code == 422


@pytest.mark.asyncio
async def test_list_pages_use_id_to_break_equal_update_times(task_client, export_db):
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).values(updated_at=datetime(2026, 1, 1)))
    pages = []
    for page in [1, 2]:
        response = await task_client.get('/api/v1/questions/', headers=headers(),
            params={'type': 1, 'page': page, 'page_size': 2})
        assert response.status_code == 200
        pages.append([item['id'] for item in response.json()['data']['items']])
    assert pages == [[501, 500], [499, 498]]


@pytest.mark.asyncio
async def test_all_32_filter_combinations_match_list_preview_and_real_download(task_client, export_db):
    # Truth-table fixture: each bit independently satisfies one predicate.
    # Expected membership is the subset lattice, independent of SQL building.
    async with export_db.factory.begin() as db:
        await db.execute(delete(Question))
        db.add(Subject(id=2, name='child', sort=1, parent_id=1))
        tags = [Tag(id=i, name=f'matrix-tag-{i}') for i in [1, 2, 3]]
        db.add_all(tags)
        await db.flush()
        for flags in range(32):
            matching_tags = [tags[0], tags[1]] if flags & 1 else [tags[1] if flags & 8 else tags[0]]
            db.add(Question(id=flags + 1, type=1 if flags & 2 else 2,
                subject_id=1 if flags & 4 else 2,
                difficulty=(3 if flags & 1 else 1) if flags & 8 else 5,
                content=f'{"NEEDLE" if flags & 1 else "other"} row {flags + 1}',
                answer='A', options=['A', 'B'], images=[],
                tags=matching_tags if flags & 16 else [tags[2]],
                updated_at=datetime(2026, 1, 1)))
    predicates = [
        ('keyword', 'needle'), ('type', 1), ('subject_id', 1),
        ('difficulty', [3, 1, 3]), ('tag_ids', [2, 1, 2]),
    ]
    for mask in range(32):
        filters = {key: value for bit, (key, value) in enumerate(predicates) if mask & (1 << bit)}
        query = {('tag_id' if key == 'tag_ids' else key): ','.join(map(str, value))
                 if isinstance(value, list) else value for key, value in filters.items()}
        # subject 位是例外：夹具里 subject 2 的 parent_id=1（见上面），而科目筛选按子树展开，
        # 所以 subject_id=1 命中全部 32 行。这是本轮刻意改变的语义——题挂叶子时父节点必须
        # 筛得到题，否则「数学 → 年级 → 章」这棵树在列表里是死的。它不是放宽：其余四个谓词
        # 仍逐位精确，列表=预览数=真实下载三者也必须一致；「子树没有放大范围」由循环后的
        # subject_id=2 反向断言钉住。
        lattice = mask & ~4
        expected = [flags + 1 for flags in range(32) if flags & lattice == lattice]
        listed = await task_client.get('/api/v1/questions/', headers=headers(), params={**query, 'page_size': 100})
        assert listed.status_code == 200, mask
        listing = listed.json()['data']
        assert sorted(item['id'] for item in listing['items']) == expected, mask
        selection = {'scope': 'filtered', 'filters': filters}
        preview = await task_client.post('/api/v1/exports/preview-count', headers=headers(), json=selection)
        assert preview.status_code == 200, mask
        assert listing['total'] == preview.json()['data']['count'] == len(expected), mask
        created = await task_client.post('/api/v1/exports/tasks', headers=headers(), json=body(selection=selection))
        assert created.status_code == 202, mask
        task_id = created.json()['data']['id']
        assert created.json()['data']['total_count'] == len(expected), mask
        async with asyncio.timeout(20):
            while True:
                response = await task_client.get(f'/api/v1/exports/tasks/{task_id}', headers=headers())
                assert response.status_code == 200
                task = response.json()['data']
                if task['status'] in ['succeeded', 'failed', 'cancelled', 'expired']:
                    break
                await asyncio.sleep(0.05)
        assert task['status'] == 'succeeded', (mask, task)
        downloaded = await task_client.get(f'/api/v1/exports/tasks/{task_id}/download', headers=headers())
        assert downloaded.status_code == 200, mask
        assert [row['id'] for row in downloaded.json()] == expected, mask

    # 反向断言：只筛子节点 subject 2 时，必须恰好是挂在 2 上的那些行（flags & 4 == 0）。
    # 没有这条，「按子树筛」可以靠返回全表蒙过上面所有断言。
    expected_child = [flags + 1 for flags in range(32) if (flags & 4) == 0]
    listed_child = await task_client.get('/api/v1/questions/', headers=headers(),
                                         params={'subject_id': 2, 'page_size': 100})
    assert listed_child.status_code == 200
    assert sorted(item['id'] for item in listed_child.json()['data']['items']) == expected_child
    preview_child = await task_client.post('/api/v1/exports/preview-count', headers=headers(),
                                           json={'scope': 'filtered', 'filters': {'subject_id': 2}})
    assert preview_child.json()['data']['count'] == len(expected_child)


@pytest.mark.asyncio
async def test_no_matches_and_empty_selected_do_not_expand_to_all(task_client):
    selection = {'scope': 'filtered', 'filters': {'keyword': 'no-such-matrix-question', 'tag_ids': [9999]}}
    listed = await task_client.get('/api/v1/questions/', headers=headers(),
        params={'keyword': 'no-such-matrix-question', 'tag_id': '9999'})
    preview = await task_client.post('/api/v1/exports/preview-count', headers=headers(), json=selection)
    assert listed.json()['data']['total'] == preview.json()['data']['count'] == 0
    assert (await task_client.post('/api/v1/exports/tasks', headers=headers(), json=body(selection=selection))).status_code == 422
    assert (await task_client.post('/api/v1/exports/tasks', headers=headers(),
        json=body(selection={'scope': 'selected', 'question_ids': []}))).status_code == 422
