"""Public quantity and responsiveness checks use the bounded task runtime."""
import asyncio
import pytest
from sqlalchemy import event
from tests.export_task_support import export_db
from tests.test_export_task_api import task_client, headers, body


@pytest.mark.asyncio
@pytest.mark.parametrize('selection', [
    {'scope': 'selected', 'question_ids': list(range(1, 502))},
    {'scope': 'filtered', 'filters': {'subject_id': 1}}])
async def test_oversized_export_rejected_without_parent_loading_content(task_client, export_db, selection):
    statements = []
    def capture(connection, cursor, statement, parameters, context, many):
        statements.append(statement)
    event.listen(export_db.engine.sync_engine, 'before_cursor_execute', capture)
    try:
        response = await task_client.post('/api/v1/exports/tasks', json=body(selection=selection), headers=headers())
        assert response.status_code == 413
        assert not any('questions.content' in statement for statement in statements)
    finally:
        event.remove(export_db.engine.sync_engine, 'before_cursor_execute', capture)


@pytest.mark.asyncio
async def test_private_disk_capacity_returns_503(task_client):
    environment = task_client.environment
    # The existing generation marker already exceeds this isolated file budget.
    environment.files.limits = environment.files.limits.model_copy(update={'disk_bytes': 1})
    response = await task_client.post('/api/v1/exports/tasks', json=body(), headers=headers())
    assert response.status_code == 503
