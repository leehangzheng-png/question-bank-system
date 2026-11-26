"""统计面板：概览、各维度聚合与新加的按知识点/按章节 Top N。"""
import pytest

from tests.conftest import create_test_question, create_test_subject, create_test_tag


@pytest.mark.asyncio
async def test_overview_and_distributions(client, auth_headers):
    subject = await create_test_subject(client, name='统计科目', headers=auth_headers)
    await create_test_question(client, subject_id=subject['id'], content='统计题一', headers=auth_headers)
    await create_test_question(client, subject_id=subject['id'], content='统计题二', type=3,
        options=[], answer=True, headers=auth_headers)
    await create_test_tag(client, name='统计标签', headers=auth_headers)

    overview = (await client.get('/api/stats/overview', headers=auth_headers)).json()['data']
    assert overview['total_questions'] >= 2 and overview['total_tags'] >= 1
    assert {'total_questions', 'total_subjects', 'total_tags', 'last_import_time'} <= set(overview)

    by_type = (await client.get('/api/stats/by-type', headers=auth_headers)).json()['data']
    assert {item['type'] for item in by_type} == {1, 2, 3, 4, 5}, '五种题型即使为 0 也要给出来'
    assert all(0 <= item['percentage'] <= 100 for item in by_type)

    by_difficulty = (await client.get('/api/stats/by-difficulty', headers=auth_headers)).json()['data']
    assert [item['difficulty'] for item in by_difficulty] == [1, 2, 3, 4, 5]


@pytest.mark.asyncio
async def test_by_tag_ranks_tags_by_question_count(client, auth_headers):
    subject = await create_test_subject(client, name='标签统计科目', headers=auth_headers)
    busy = await create_test_tag(client, name='统计·高频', headers=auth_headers)
    rare = await create_test_tag(client, name='统计·低频', headers=auth_headers)
    for index in range(3):
        await create_test_question(client, subject_id=subject['id'], content=f'高频题 {index}',
            headers=auth_headers, tag_ids=[busy['id']])
    await create_test_question(client, subject_id=subject['id'], content='低频题',
        headers=auth_headers, tag_ids=[rare['id']])

    data = (await client.get('/api/stats/by-tag?limit=50', headers=auth_headers)).json()['data']
    names = [item['tag_name'] for item in data]
    assert names.index('统计·高频') < names.index('统计·低频'), '题多的标签要排在前面'
    assert data[names.index('统计·高频')]['count'] == 3
    limited = (await client.get('/api/stats/by-tag?limit=1', headers=auth_headers)).json()['data']
    assert len(limited) == 1
    assert (await client.get('/api/stats/by-tag?limit=0', headers=auth_headers)).status_code == 422


@pytest.mark.asyncio
async def test_by_tag_prefix_separates_knowledge_points_from_chapter_tags(client, auth_headers):
    subject = await create_test_subject(client, name='前缀统计科目', headers=auth_headers)
    knowledge = await create_test_tag(client, name='知识点:前缀考点', headers=auth_headers)
    chapter = await create_test_tag(client, name='章:前缀章节', headers=auth_headers)
    for index in range(2):
        await create_test_question(client, subject_id=subject['id'], content=f'前缀题 {index}',
            headers=auth_headers, tag_ids=[knowledge['id'], chapter['id']])

    only_kp = (await client.get('/api/stats/by-tag?limit=50&prefix=知识点', headers=auth_headers)).json()['data']
    assert [item['tag_name'] for item in only_kp] == ['知识点:前缀考点'], '章节标签不能混进知识点榜'
    assert only_kp[0]['count'] == 2

    everything = (await client.get('/api/stats/by-tag?limit=50', headers=auth_headers)).json()['data']
    assert {'知识点:前缀考点', '章:前缀章节'} <= {item['tag_name'] for item in everything}

    assert (await client.get('/api/stats/by-tag?prefix=随便', headers=auth_headers)).status_code == 422


@pytest.mark.asyncio
async def test_by_chapter_only_counts_leaf_subjects(client, auth_headers):
    root = await create_test_subject(client, name='统计学科根', headers=auth_headers)
    chapter = await create_test_subject(client, name='统计章节甲', headers=auth_headers,
        parent_id=root['id'])
    deeper = await create_test_subject(client, name='统计小节', headers=auth_headers,
        parent_id=chapter['id'])
    await create_test_question(client, subject_id=chapter['id'], content='章节题', headers=auth_headers)
    await create_test_question(client, subject_id=deeper['id'], content='小节题', headers=auth_headers)
    await create_test_question(client, subject_id=root['id'], content='根题目', headers=auth_headers)

    data = (await client.get('/api/stats/by-chapter?limit=50', headers=auth_headers)).json()['data']
    by_name = {item['subject_name']: item for item in data}
    assert '统计小节' in by_name and by_name['统计小节']['count'] == 1
    assert '统计小节' in {item['subject_name'] for item in data}
    assert '统计学科根' not in by_name, '有下级的节点不算章节'
    assert '统计章节甲' not in by_name, '章节甲下面还有小节，也不算叶子'
    assert by_name['统计小节']['parent_name'] == '统计章节甲', '要带上级名字，避免同名章节混淆'
