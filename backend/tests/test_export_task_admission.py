"""Transactional admission and ownership through real independent connections."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import pytest
from sqlalchemy import delete, func, select
from app.exceptions import AppError
from app.models.export_task import ExportTask
from app.models.export_task_admission import ExportTaskAdmission
from app.schemas.export_task import ExportTaskInput
from app.services.export_tasks.contracts import ExportTaskLimits
from app.config import settings
from tests.export_task_support import export_db

GENERATION = 'a' * 32

def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)

def payload(request_id=None, **kwargs):
    return ExportTaskInput(request_id=request_id or uuid4(), format=kwargs.pop('format', 'json'),
                           selection={'scope': 'selected', 'question_ids': kwargs.pop('ids', [1])}, **kwargs)

def repo(export_db, **limits):
    from app.repositories.export_task_repo import ExportTaskRepository
    budget = ExportTaskLimits.from_settings(settings).model_copy(update=limits)
    return ExportTaskRepository(export_db.factory, budget)


@pytest.mark.asyncio
async def test_response_loss_reuses_request(export_db):
    repository = repo(export_db)
    body = payload(ids=[2, 1, 2])
    first = await repository.enqueue(1, 'test-1', body, (1, 2), GENERATION, now())
    retry = await repository.enqueue(1, 'test-1', payload(body.request_id, ids=[1, 2]), (1, 2), GENERATION, now())
    assert retry.id == first.id
    with pytest.raises(AppError) as error:
        await repository.enqueue(1, 'test-1', payload(body.request_id, format='csv'), (1,), GENERATION, now())
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_concurrent_admission_never_exceeds_limits(export_db):
    repository = repo(export_db)
    async def attempt(user_id):
        try:
            return await repository.enqueue(user_id, f'test-{user_id}', payload(), (1,), GENERATION, now())
        except AppError as error:
            return error.status_code
    results = await asyncio.gather(*(attempt(1) for _ in range(8)))
    assert sum(isinstance(row, ExportTask) for row in results) == 3
    assert results.count(429) == 5
    results = await asyncio.gather(*(attempt(user_id) for user_id in range(2, 26)))
    assert results.count(429) == 7
    async with export_db.factory() as db:
        assert (await db.execute(select(func.count()).select_from(ExportTask))).scalar_one() == 20


@pytest.mark.asyncio
async def test_same_request_race_and_retry_at_capacity(export_db):
    repository = repo(export_db, max_active=1, max_active_per_user=1)
    body = payload()
    first, second = await asyncio.gather(*(
        repository.enqueue(1, 'test-1', body, (1,), GENERATION, now()) for _ in range(2)
    ))
    assert first.id == second.id
    assert (await repository.enqueue(1, 'test-1', body, (1,), GENERATION, now())).id == first.id
    with pytest.raises(AppError) as error:
        await repository.enqueue(2, 'test-2', payload(), (1,), GENERATION, now())
    assert error.value.status_code == 429


@pytest.mark.asyncio
async def test_missing_admission_seed_fails_closed(export_db):
    repository = repo(export_db)
    async with export_db.factory.begin() as db:
        await db.execute(delete(ExportTaskAdmission))
    with pytest.raises(AppError) as error:
        await repository.enqueue(1, 'test-1', payload(), (1,), GENERATION, now())
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_owner_only_and_stable_pagination(export_db):
    repository = repo(export_db)
    timestamp = now()
    rows = [await repository.enqueue(1, 'test-1', payload(), (1,), GENERATION, timestamp) for _ in range(3)]
    for operation in (repository.get_owned, repository.request_cancel):
        with pytest.raises(AppError) as error:
            await operation(2, rows[0].id, *([timestamp] if operation == repository.request_cancel else []))
        assert error.value.status_code == 404
    page = await repository.list_owned(1, 1, 2)
    assert page.total == 3
    assert [row.id for row in page.items] == sorted(row.id for row in rows)[:2]
    assert (await repository.list_owned(2, 1, 2)).total == 0
    with pytest.raises(AppError) as error:
        await repository.list_owned(1, 1, 51)
    assert error.value.status_code == 422


@pytest.mark.asyncio
async def test_cancelled_queued_task_cannot_be_claimed(export_db):
    repository = repo(export_db)
    task = await repository.enqueue(1, 'test-1', payload(), (1,), GENERATION, now())
    assert (await repository.request_cancel(1, task.id, now())).status == 'cancelled'
    assert await repository.claim_next(GENERATION, now()) is None
    assert (await repository.request_cancel(1, task.id, now())).status == 'cancelled'


@pytest.mark.asyncio
async def test_cancel_committed_before_success_wins_and_stale_claim_is_rejected(export_db):
    repository = repo(export_db)
    task = await repository.enqueue(1, 'test-1', payload(), (1,), GENERATION, now())
    claim = await repository.claim_next(GENERATION, now())
    assert claim.task_id == task.id
    stale = claim.model_copy(update={'claim_token': 'b' * 32})
    assert await repository.finish(stale, 'failed', None, 'worker_failed', now()) is False
    assert (await repository.request_cancel(1, task.id, now())).status == 'cancelling'
    assert await repository.finish(claim, 'succeeded', None, None, now()) is False
    assert await repository.finish(claim, 'cancelled', None, None, now()) is True
    assert (await repository.get_owned(1, task.id)).status == 'cancelled'


@pytest.mark.asyncio
async def test_only_one_claim_and_fifo_with_id_tie_breaker(export_db):
    repository = repo(export_db)
    timestamp = now()
    rows = [await repository.enqueue(1, 'test-1', payload(), (1,), GENERATION, timestamp) for _ in range(2)]
    claims = await asyncio.gather(*(repository.claim_next(GENERATION, now()) for _ in range(2)))
    claim = next(row for row in claims if row is not None)
    assert claims.count(None) == 1
    assert claim.task_id == min(row.id for row in rows)


@pytest.mark.asyncio
async def test_public_service_retry_does_not_resolve_changed_membership(export_db):
    from app.services.export_tasks.service import ExportTaskService
    from app.models.question import Question
    repository = repo(export_db)
    files = SimpleNamespace(generation=GENERATION, quota_available=lambda: True)
    from app.services.maintenance_service import MaintenanceCoordinator
    coordinator = MaintenanceCoordinator()
    service = ExportTaskService(repository, export_db.factory, files, coordinator, repository.limits)
    user = SimpleNamespace(id=1, username='test-1')
    body = payload(ids=list(range(1, 501)))
    first = await service.create(user, body)
    assert first.total_count == 500
    async with export_db.factory.begin() as db:
        await db.execute(delete(Question).where(Question.id == 1))
    retry = await service.create(user, body)
    assert retry.id == first.id
    assert (await service.get(1, first.id)).id == first.id
    assert (await service.list(1, 1, 20)).items[0].id == first.id
    assert (await service.cancel(1, first.id)).status == 'cancelled'


@pytest.mark.asyncio
async def test_queued_cancel_and_claim_race_has_one_winner(export_db):
    repository = repo(export_db)
    task = await repository.enqueue(1, 'test-1', payload(), (1,), GENERATION, now())
    cancelled, claim = await asyncio.gather(repository.request_cancel(1, task.id, now()),
                                            repository.claim_next(GENERATION, now()))
    if claim is None:
        assert cancelled.status == 'cancelled'
    else:
        assert cancelled.status == 'cancelling'
        assert await repository.finish(claim, 'succeeded', None, None, now()) is False
        assert await repository.finish(claim, 'cancelled', None, None, now()) is True
    assert (await repository.get_owned(1, task.id)).status == 'cancelled'


@pytest.mark.asyncio
async def test_normalized_filter_values_reuse_request(export_db):
    repository = repo(export_db)
    body = ExportTaskInput(request_id=uuid4(), format='json', selection={
        'scope': 'filtered', 'filters': {'difficulty': 3, 'tag_ids': [4, 2, 4]}})
    first = await repository.enqueue(1, 'test-1', body, (1,), GENERATION, now())
    equivalent = body.model_copy(update={'selection': body.selection.model_copy(update={
        'filters': body.selection.filters.model_copy(update={'difficulty': [3], 'tag_ids': [2, 4]})})})
    assert (await repository.enqueue(1, 'test-1', equivalent, (1,), GENERATION, now())).id == first.id
