"""批次科目映射：一个批次把不同文件路由到不同科目叶子，并把结果逐件落台账。

没有它，「数学 → 年级 → 教材章」这棵树只有两种用法：整批进一个节点，或者按章切
32 个批次（32 份台账、32 个备份点、32 次维护窗口）。这里钉的是路由的正确性与
「路由事实进台账」这件事——续跑与报告要能复现当初的归属，而不是相信映射表今天长什么样。
"""
import sqlalchemy as sa

import pytest

from app.exceptions import BadRequestError
from app.models.import_batch import ImportBatch, ImportBatchItem
from app.models.question import Question
from app.models.subject import Subject
from app.services.import_batch import service, worker
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, two_choice_questions, write_corpus,
)

PEI_YI = '培优专题/专题1.1 有理数（解析版）.docx'
PEI_ER = '培优专题/专题2.1 整式（解析版）.docx'
TONG_YI = '同步讲义/第01讲 三角形有关的线段（教师版）.docx'
KE_TANG = '课堂练习/甲.docx'


async def add_subjects(maker, names):
    """建 数学 → 年级 → 章 的三层，返回 {名字: id}。"""
    async with maker() as db:
        created = {}
        root = Subject(name='数学', parent_id=None, sort=0)
        db.add(root)
        await db.flush()
        created['数学'] = root.id
        for name, parent in names:
            node = Subject(name=name, parent_id=created[parent], sort=0)
            db.add(node)
            await db.flush()
            created[name] = node.id
        await db.commit()
    return created


async def make_corpus(env, names):
    maker, corpus, monkeypatch = env
    write_corpus(corpus, {name: docx_bytes(name) for name in names})
    stub_extraction(monkeypatch, {name: two_choice_questions() for name in names})
    return maker, corpus


async def create(maker, corpus, request_id, **over):
    async with maker() as db:
        return await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global',
            duplicate_policy='skip', subject_id=1, tag_ids=[], request_id=request_id, **over)


async def item_rows(maker, batch_id):
    async with maker() as db:
        rows = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch_id).order_by(ImportBatchItem.ordinal))).scalars().all()
        return {row.rel_path: row for row in rows}


async def question_subjects(maker):
    async with maker() as db:
        return sorted((await db.execute(sa.select(Question.content, Question.subject_id)
                                        )).all(), key=lambda row: row[0])


async def test_subject_map_routes_each_item(batch_env):
    maker, corpus = await make_corpus(batch_env, (PEI_YI, PEI_ER, TONG_YI, KE_TANG))
    ids = await add_subjects(maker, [('七年级', '数学'), ('11 三角形', '七年级')])
    batch = await create(maker, corpus, 'sm01' + '0' * 28, subject_map={
        '培优专题': ids['七年级'], '同步讲义/第01讲 三角形有关的线段（教师版）.docx': ids['11 三角形'],
    })
    rows = await item_rows(maker, batch.id)

    assert rows[PEI_YI].subject_id == ids['七年级'], rows[PEI_YI].subject_id
    assert rows[PEI_ER].subject_id == ids['七年级']
    # 最长前缀优先：整条文件名比顶层目录更具体
    assert rows[TONG_YI].subject_id == ids['11 三角形'], rows[TONG_YI].subject_id
    # 没命中任何规则：留 NULL，执行时落回批次默认科目
    assert rows[KE_TANG].subject_id is None

    summary = await worker.run_batch(batch.id, generation='g' * 32)
    assert summary.failed == 0 and summary.succeeded == 4, summary
    landed = dict(await question_subjects(maker))
    # 每题两行内容相同，所以按科目计数：七年级 4 题、11 三角形 2 题、默认科目 1 有 2 题
    counts = {}
    async with maker() as db:
        for subject_id, in (await db.execute(sa.select(Question.subject_id))).all():
            counts[subject_id] = counts.get(subject_id, 0) + 1
    assert counts == {ids['七年级']: 4, ids['11 三角形']: 2, 1: 2}, counts


async def test_prefix_matches_on_path_segments_not_substrings(batch_env):
    """映射键必须是完整目录段：半截前缀要么静默不命中，要么干脆拒绝创建。

    静默不命中是这里最危险的失败方式——整批会悄悄落回默认科目，台账看起来仍然"成功"。
    所以「培优」这种谁都命不中的键在创建时就被挡下，而「培优专题」不会吃掉「培优专题X」。
    """
    maker, corpus = await make_corpus(batch_env, ('培优专题/甲.docx', '培优专题X/乙.docx'))
    ids = await add_subjects(maker, [('七年级', '数学')])

    with pytest.raises(BadRequestError, match='一个文件都没命中'):
        await create(maker, corpus, 'sm02a' + '0' * 27, subject_map={'培优': ids['七年级']})

    batch = await create(maker, corpus, 'sm02b' + '0' * 27, subject_map={'培优专题': ids['七年级']})
    rows = await item_rows(maker, batch.id)
    assert rows['培优专题/甲.docx'].subject_id == ids['七年级']
    assert rows['培优专题X/乙.docx'].subject_id is None, '段边界必须参与匹配'


async def test_invalid_subject_maps_are_rejected_at_creation(batch_env):
    maker, corpus = await make_corpus(batch_env, (PEI_YI,))
    ids = await add_subjects(maker, [('七年级', '数学')])

    for bad, phrase in (
        ({'': ids['七年级']}, '不能为空'),
        ({'../外部': ids['七年级']}, '语料目录内'),
        ({'/绝对路径': ids['七年级']}, '语料目录内'),
        ({'培优专题': 999999}, '不存在的科目'),
    ):
        with pytest.raises(BadRequestError, match=phrase):
            await create(maker, corpus, 'sm03' + '0' * 28, subject_map=bad)

    monkey_rules = {f'目录{index}': ids['七年级'] for index in range(501)}
    with pytest.raises(BadRequestError, match='500'):
        await create(maker, corpus, 'sm04' + '0' * 28, subject_map=monkey_rules)


async def test_subject_map_and_auto_review_are_part_of_the_idempotency_fingerprint(batch_env):
    """同一 request_id 改了参数必须被拒绝，不能静默返回旧批次。

    auto_review 这一项是补漏：第二轮复审记录过「幂等指纹漏 auto_review」，
    但当时只把参数加进函数签名、没加进 payload，所以改 auto_review 仍会被当成同参数。
    """
    maker, corpus = await make_corpus(batch_env, (PEI_YI,))
    ids = await add_subjects(maker, [('七年级', '数学')])
    first = await create(maker, corpus, 'sm05' + '0' * 28)
    assert first.subject_map == {}

    with pytest.raises(BadRequestError, match='不同批次参数'):
        await create(maker, corpus, 'sm05' + '0' * 28, subject_map={'培优专题': ids['七年级']})
    with pytest.raises(BadRequestError, match='不同批次参数'):
        await create(maker, corpus, 'sm05' + '0' * 28, auto_review=False)


async def test_view_and_items_expose_the_routing(batch_env):
    from app.services.import_batch import queries, service as batch_service

    maker, corpus = await make_corpus(batch_env, (PEI_YI, KE_TANG))
    ids = await add_subjects(maker, [('七年级', '数学')])
    batch = await create(maker, corpus, 'sm06' + '0' * 28, subject_map={'培优专题': ids['七年级']})
    async with maker() as db:
        view = await queries.batch_view(db, batch.id)
        listed = await batch_service.list_items(db, batch.id)
    assert view['subject_map'] == {'培优专题': ids['七年级']}
    assert view['subject_id'] == 1, '批次默认科目仍然是 subject_id，映射只是覆盖它'
    routed = {row.rel_path: row.subject_id for row in listed}
    assert routed[PEI_YI] == ids['七年级'] and routed[KE_TANG] is None


async def test_resume_keeps_the_original_routing(batch_env):
    """续跑不能重新解释映射：台账里已经写死的归属必须原样使用。"""
    maker, corpus = await make_corpus(batch_env, (PEI_YI,))
    ids = await add_subjects(maker, [('七年级', '数学'), ('八年级', '数学')])
    batch = await create(maker, corpus, 'sm07' + '0' * 28, subject_map={'培优专题': ids['七年级']})
    async with maker() as db:
        row = (await db.execute(sa.select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id))).scalar_one()
        row.subject_id = ids['八年级']          # 模拟台账已落定的历史归属
        await db.commit()

    await worker.run_batch(batch.id, generation='g' * 32)
    async with maker() as db:
        subjects = set((await db.execute(sa.select(Question.subject_id))).scalars())
    assert subjects == {ids['八年级']}, subjects
    async with maker() as db:
        stored = await db.get(ImportBatch, batch.id)
        assert stored.subject_map == {'培优专题': ids['七年级']}, '映射表本身不该被执行结果改写'
