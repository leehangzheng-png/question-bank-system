"""批次 API：创建/查询/取消/续跑，权限与双前缀（P3 Task 5）。"""
import re
from pathlib import Path

import pytest
import pytest_asyncio

from app.exceptions import BadRequestError, NotFoundError
from app.main import ROUTE_REGISTRY, app
from app.api import imports as api
from app.services.import_batch import service, worker
from tests.import_batch_support import (
    batch_env, docx_bytes, owner, stub_extraction, two_choice_questions, write_corpus,
)

ANALYSIS = '培优专题/专题1.4 有理数的乘除（人教版）（解析版）.docx'
PAPER = '培优专题/专题1.4 有理数的乘除（人教版）（原卷版）.docx'

pytestmark = pytest.mark.asyncio


def registered_paths(application) -> set[str]:
    """摊平已注册路径。

    FastAPI 0.165 起 `include_router` 是惰性的：`app.routes` 里放的是
    `_IncludedRouter` 代理，真正的 `APIRoute` 在它的 `original_router` 里，
    且内层 path 不带前缀（前缀记在 `include_context.prefix`）。
    """
    paths = set()
    for route in application.routes:
        context = getattr(route, 'include_context', None)
        if context is None:
            paths.add(route.path)
            continue
        for inner in route.original_router.routes:
            paths.add(context.prefix + inner.path)
    return paths


@pytest_asyncio.fixture
async def env_batch(batch_env):
    maker, corpus, monkeypatch = batch_env
    write_corpus(corpus, {name: docx_bytes(name) for name in (ANALYSIS, PAPER)})
    calls = stub_extraction(monkeypatch, {name: two_choice_questions() for name in (ANALYSIS, PAPER)})
    return maker, corpus, calls


def _body(corpus, request_id='a' * 32, **over):
    values = dict(corpus_root=str(corpus), patterns=('*.docx',),
                  source_version_policy='analysis_only', dedup_scope='global',
                  duplicate_policy='skip', subject_id=1, tag_ids=[], request_id=request_id,
                  auto_review=True)
    values.update(over)
    return api.BatchCreateRequest(**values)


async def test_create_endpoint_returns_ledger_without_starting(env_batch):
    maker, corpus, _calls = env_batch
    response = await api.create_import_batch(_body(corpus), owner())
    data = response.data
    assert re.fullmatch(r'[0-9a-f]{32}', data['batch_id'])
    assert data['total_items'] == 2
    assert data['status'] == 'queued', '创建不得自动开跑数小时的批量导入'
    assert data['budget_snapshot']['smart_doc_max_images'] >= 1


async def test_batch_write_endpoints_reject_non_admin(client, db_session):
    """写侧（创建/续跑/取消）必须由真实 HTTP 返回 403，匿名返回 401。

    复审 Minor 7：`inspect.signature` 只能证明声明里挂了依赖，证明不了传输层生效。
    注意这里只断言"到不了业务层"的分支：批次端点自己开会话（走台账库），
    而 ASGI 夹具绑的是那条共享内存连接，业务分支由 batch_env 那一层的测试覆盖。
    """
    from app.models.user import User
    from app.services.auth_service import create_access_token

    reader = User(username='batch-reader', password_hash='unused', role='user')
    db_session.add(reader)
    await db_session.flush()
    user_headers = {'Authorization': 'Bearer ' + create_access_token(
        {'sub': reader.username, 'role': 'user'})}

    payload = {'corpus_root': 'E:/不存在', 'patterns': ['*.docx'], 'subject_id': 1,
               'request_id': 'a' * 32}
    for method, path in (
        ('POST', '/api/imports/batch'),
        ('POST', '/api/imports/batch/' + 'b' * 32 + '/resume'),
        ('POST', '/api/imports/batch/' + 'b' * 32 + '/cancel'),
        ('POST', '/api/v1/imports/batch'),
    ):
        response = await client.request(method, path, json=payload, headers=user_headers)
        assert response.status_code == 403, (method, path, response.status_code)
        anonymous = await client.request(method, path, json=payload)
        assert anonymous.status_code == 401, (method, path, anonymous.status_code)


async def test_batches_view_lists_and_filters_ledger_rows(env_batch):
    """崩溃或重启后要先找回批次 id，不能只靠翻日志（复审 Minor 10）。"""
    from datetime import datetime, timezone

    from app.main import app as fastapi_app
    from app.services.import_batch import queries

    maker, corpus, _calls = env_batch
    write_corpus(corpus, {name: docx_bytes(name) for name in (ANALYSIS, PAPER)})
    paths = registered_paths(fastapi_app)
    assert '/api/imports/batch' in paths and '/api/v1/imports/batch' in paths

    async with maker() as db:
        batch = await service.create_batch(
            db, user=owner(), corpus_root=str(corpus), patterns=('*.docx',),
            source_version_policy='analysis_only', dedup_scope='global', duplicate_policy='skip',
            subject_id=1, tag_ids=[], request_id='d' * 32)
    async with maker() as db:
        rows, total = await queries.batches_view(db, owner().id)
    assert total == 1 and rows[0]['batch_id'] == batch.id
    assert rows[0]['status'] == 'queued'
    assert rows[0]['created_at'].endswith('Z')
    async with maker() as db:
        assert (await queries.batches_view(db, owner().id, status='completed'))[1] == 0
        assert (await queries.batches_view(db, owner().id + 999))[1] == 0


async def test_status_endpoint_returns_three_column_summary(env_batch):
    maker, corpus, _calls = env_batch
    created = (await api.create_import_batch(_body(corpus, request_id='b' * 32), owner())).data
    batch_id = created['batch_id']
    await worker.run_batch(batch_id, generation='g' * 32)

    status = (await api.get_import_batch_status(batch_id, owner())).data
    assert status['succeeded'] == 1 and status['skipped'] == 1 and status['failed'] == 0
    assert status['questions_imported'] == 2
    assert status['by_skip_code'] == {'version_policy': 1}
    assert status['auto_review'] is True
    # can_resume = "现在点续跑会不会被接受"：已结束的批次不再接受
    assert status['lease_until'] is None
    assert status['can_resume'] is False


async def test_status_reports_live_lease_and_resume_availability(env_batch):
    maker, corpus, _calls = env_batch
    from datetime import datetime, timedelta, timezone

    from app.models.import_batch import ImportBatch

    created = (await api.create_import_batch(_body(corpus, request_id='c' * 32), owner())).data
    assert created['can_resume'] is True, '新建的 queued 批次应当可以续跑'
    async with maker() as db:
        row = await db.get(ImportBatch, created['batch_id'])
        row.status = 'running'
        row.claim_token = 'live' * 16
        row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=7)
        await db.commit()

    status = (await api.get_import_batch_status(created['batch_id'], owner())).data
    assert status['can_resume'] is False
    assert status['lease_until'].endswith('Z'), 'UTC 时刻必须带 Z，否则前端按本地时间显示'
    assert status['created_at'].endswith('Z')


async def test_items_endpoint_filters_by_status(env_batch):
    maker, corpus, _calls = env_batch
    created = (await api.create_import_batch(_body(corpus, request_id='e' * 32), owner())).data
    batch_id = created['batch_id']
    await worker.run_batch(batch_id, generation='g' * 32)

    skipped = (await api.list_import_batch_items(batch_id, 'skipped', 50, 0, owner())).data
    assert [row['rel_path'] for row in skipped['items']] == [PAPER]
    assert skipped['total'] == 1
    assert len(skipped['items'][0]['sha256']) == 64, '台账条目必须带摘要，续跑去重才可比对'
    everything = (await api.list_import_batch_items(batch_id, None, 50, 0, owner())).data
    assert everything['total'] == 2


async def test_cancel_then_resume_imports_only_remaining_items(env_batch):
    import asyncio

    maker, corpus, calls = env_batch
    created = (await api.create_import_batch(_body(corpus, request_id='d' * 32), owner())).data
    batch_id = created['batch_id']
    cancelled = (await api.cancel_import_batch(batch_id, owner())).data
    assert cancelled['status'] == 'cancelling'
    assert cancelled['can_resume'] is True, '取消中的批次应当可以再续跑（撤销取消意图）'

    resumed = (await api.resume_import_batch(batch_id, owner())).data
    assert resumed['status'] in ('queued', 'running')
    # resume 必须真的把批次交给后台执行器（测试里等它跑完，而不是自己再调一次）
    await asyncio.gather(*list(api._batch_tasks))
    status = (await api.get_import_batch_status(batch_id, owner())).data
    assert status['succeeded'] == 1
    assert calls['calls'] == [Path(ANALYSIS).name]


async def test_unknown_batch_id_is_404(env_batch):
    maker, _corpus, _calls = env_batch
    with pytest.raises(NotFoundError):
        await api.get_import_batch_status('f' * 32, owner())


async def test_invalid_policy_or_missing_directory_is_400(env_batch):
    maker, corpus, _calls = env_batch
    with pytest.raises(BadRequestError, match='source_version_policy'):
        await api.create_import_batch(_body(corpus, source_version_policy='both'), owner())
    with pytest.raises(BadRequestError, match='目录'):
        await api.create_import_batch(_body(corpus / '不存在'), owner())


async def test_same_request_id_returns_the_same_batch(env_batch):
    maker, corpus, _calls = env_batch
    first = (await api.create_import_batch(_body(corpus, request_id='e' * 32), owner())).data
    second = (await api.create_import_batch(_body(corpus, request_id='e' * 32), owner())).data
    assert first['batch_id'] == second['batch_id']


def test_batch_routes_are_registered_under_both_prefixes():
    paths = registered_paths(app)
    for prefix in ('/api', '/api/v1'):
        assert f'{prefix}/imports/batch' in paths
        assert f'{prefix}/imports/batch/{{batch_id}}' in paths
        assert f'{prefix}/imports/batch/{{batch_id}}/items' in paths
        assert f'{prefix}/imports/batch/{{batch_id}}/cancel' in paths
        assert f'{prefix}/imports/batch/{{batch_id}}/resume' in paths
    assert any(router is api.router for router, _path, _tag in ROUTE_REGISTRY)

async def test_create_accepts_subject_map_and_shows_it_in_the_view(env_batch):
    """映射要能在台账视图里读回来：操作者必须看得见这批会往哪些科目路由。"""
    from app.models.subject import Subject

    maker, corpus, _calls = env_batch
    async with maker() as db:
        node = Subject(name='七年级', parent_id=None, sort=0)
        db.add(node)
        await db.flush()
        child_id = node.id
        await db.commit()
    response = await api.create_import_batch(
        _body(corpus, request_id='c3' + '0' * 30, subject_map={'培优专题': child_id}), owner())
    assert response.data['subject_map'] == {'培优专题': child_id}
    assert response.data['subject_id'] == 1, '默认科目仍在，映射只是覆盖它'


async def test_create_rejects_unknown_and_dead_subject_rules(env_batch):
    maker, corpus, _calls = env_batch
    with pytest.raises(BadRequestError, match='不存在的科目'):
        await api.create_import_batch(
            _body(corpus, request_id='c4' + '0' * 30, subject_map={'培优专题': 99999}), owner())
    with pytest.raises(BadRequestError, match='一个文件都没命中'):
        await api.create_import_batch(
            _body(corpus, request_id='c5' + '0' * 30, subject_map={'写错的目录': 1}), owner())


async def test_auto_review_change_is_rejected_for_the_same_request_id(env_batch):
    """第二轮复审记录过「幂等指纹漏 auto_review」，但当时只加了参数没进 payload。

    这条从 HTTP 入口钉住：同 request_id 改 auto_review 必须被拒，不能静默返回旧批次。
    """
    maker, corpus, _calls = env_batch
    await api.create_import_batch(
        _body(corpus, request_id='c6' + '0' * 30, auto_review=True), owner())
    with pytest.raises(BadRequestError, match='不同批次参数'):
        await api.create_import_batch(
            _body(corpus, request_id='c6' + '0' * 30, auto_review=False), owner())



async def test_create_endpoint_carries_unknown_answer_switch_into_the_ledger(env_batch):
    """开关必须从 HTTP 请求一路落到台账，并进幂等指纹（改它就不能复用旧批次）。"""
    maker, corpus, _calls = env_batch
    enabled = await api.create_import_batch(
        _body(corpus, request_id='a1' * 16, import_unknown_answers=True), owner())
    assert enabled.data['import_unknown_answers'] is True
    default = await api.create_import_batch(_body(corpus, request_id='b2' * 16), owner())
    assert default.data['import_unknown_answers'] is False
    with pytest.raises(BadRequestError, match='不同批次参数'):
        await api.create_import_batch(
            _body(corpus, request_id='a1' * 16, import_unknown_answers=False), owner())

