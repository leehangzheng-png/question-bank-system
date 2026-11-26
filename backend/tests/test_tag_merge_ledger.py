"""台账合并工具：解析、冲突预演、执行（可撤销的同一套服务）。"""
from tools import tag_merge_ledger as ledger
from app.services.tag_governance import TagUsage
from tests.conftest import create_test_question, create_test_subject, create_test_tag


def usage(id_, name, count):
    return TagUsage(id=id_, name=name, count=count)


LEDGER = """# 台账标题（应被忽略）

- 知识点:平移(1) ← 知识点:平移性质(3) ｜ 同义
- 坐标平移(1) ← 平移量加法(1)
- 不存在的目标(0) ← 平移性质(3) ｜ 缺失
"""


def test_parse_ledger_reads_pairs_counts_and_reasons():
    pairs = ledger.parse_ledger(LEDGER)
    assert len(pairs) == 3
    first = pairs[0]
    assert (first.target, first.source, first.target_count, first.source_count) == ('知识点:平移', '知识点:平移性质', 1, 3)
    assert first.reason == '同义'
    assert pairs[1].reason == '' and pairs[1].line_no == 4


def test_plan_resolves_prefixed_and_unprefixed_names():
    usages = [usage(1, '知识点:平移', 1), usage(2, '知识点:平移性质', 3)]
    plan = ledger.build_plan(usages, ledger.parse_ledger('- 平移(1) ← 平移性质(3)'))
    assert plan.summary() == {'actions': 1, 'conflicts': 0, 'missing': 0, 'self_merges': 0}
    action = plan.actions[0]
    assert (action.source.id, action.target.id) == (2, 1), '来源是「平移性质」，目标是「平移」'


def test_plan_reports_conflicts_missing_and_self_merges():
    usages = [usage(1, '知识点:平移', 1), usage(2, '知识点:坐标平移', 1),
              usage(3, '知识点:平移量加法', 1), usage(4, '知识点:重影', 1)]
    text = '\n'.join([
        '- 平移(1) ← 平移量加法(1)',
        '- 坐标平移(1) ← 平移量加法(1)',
        '- 重影(1) ← 重影(1)',
        '- 平移(1) ← 不存在的(1)',
    ])
    plan = ledger.build_plan(usages, ledger.parse_ledger(text))
    assert len(plan.actions) == 0, '同一个来源要并进两个目标时不能悄悄挑一个执行'
    assert len(plan.conflicts) == 2
    assert all('平移' in why for _, why in plan.conflicts)
    assert len(plan.self_merges) == 1
    assert len(plan.missing) == 1


async def test_execute_moves_questions_and_writes_a_reversible_log(client, auth_headers, db_session):
    subject = await create_test_subject(client, name='台账科目', headers=auth_headers)
    target = await create_test_tag(client, name='知识点:台账目标', headers=auth_headers)
    source = await create_test_tag(client, name='知识点:台账来源', headers=auth_headers)
    for index in range(2):
        await create_test_question(client, subject_id=subject['id'],
            content=f'台账题 {index}', headers=auth_headers, tag_ids=[source['id']])
    await create_test_question(client, subject_id=subject['id'],
        content='台账目标题', headers=auth_headers, tag_ids=[target['id']])

    usages = [usage(target['id'], '知识点:台账目标', 1), usage(source['id'], '知识点:台账来源', 2)]
    plan = ledger.build_plan(usages, ledger.parse_ledger('- 台账目标(1) ← 台账来源(2)'))
    results = await ledger.execute(db_session, plan.actions)
    assert results[0]['moved'] == 2

    logs = (await client.get('/api/tags/merges', headers=auth_headers)).json()['data']
    assert logs[0]['source_name'] == '知识点:台账来源' and logs[0]['moved_count'] == 2
    merged = (await client.get(f"/api/questions/?tag_id={target['id']}", headers=auth_headers)).json()['data']
    assert merged['total'] == 3
    # 台账里的合并同样可以撤销：走的是同一个 undo
    undone = await client.post(f"/api/tags/merges/{logs[0]['id']}/undo", headers=auth_headers)
    assert undone.status_code == 200 and undone.json()['data']['restored'] == 2
