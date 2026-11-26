"""EXP-03: real queued workers publish safe, readable download results."""

import asyncio
import csv
import io
import json

import pytest
from openpyxl import load_workbook
from sqlalchemy import update

from app.models.question import Question
from tests.export_task_support import export_db
from tests.test_export_task_api import task_client, body, headers
from tests.test_export_content_safety import pdf_text


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['pdf', 'xlsx', 'csv', 'json'])
async def test_queued_download_preserves_literal_text_without_formula_or_xml_execution(task_client, export_db, format):
    value = '=1+1 & literal <b>'
    # Set up the temporary fixture; all observations use the authenticated API.
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 1).values(
            content=value, options=['=1+1', 'plain'], answer='=1+1', explanation=value,
        ))
    created = await task_client.post('/api/v1/exports/tasks', headers=headers(),
        json=body(format=format, watermark=False,
                  selection={'scope': 'selected', 'question_ids': [1]}))
    assert created.status_code == 202
    task_id = created.json()['data']['id']
    async with asyncio.timeout(20):
        while True:
            response = await task_client.get(f'/api/v1/exports/tasks/{task_id}', headers=headers())
            assert response.status_code == 200
            task = response.json()['data']
            if task['status'] in ('succeeded', 'failed', 'cancelled', 'expired'):
                break
            await asyncio.sleep(0.05)
    assert task['status'] == 'succeeded', task
    assert task['can_download'] is True
    result = await task_client.get(f'/api/v1/exports/tasks/{task_id}/download', headers=headers())
    assert result.status_code == 200
    if format == 'pdf':
        assert '=1+1&literal<b>' in ''.join(pdf_text(result.content).split())
    elif format == 'xlsx':
        workbook = load_workbook(io.BytesIO(result.content), data_only=False)
        try:
            sheet = workbook.active
            assert sheet['E2'].data_type == sheet['G2'].data_type == sheet['H2'].data_type == 's'
            assert sheet['E2'].value == sheet['H2'].value == value
            assert sheet['G2'].value == '=1+1'
        finally:
            workbook.close()
    elif format == 'csv':
        rows = list(csv.reader(io.StringIO(result.content.decode('utf-8-sig'), newline='')))
        assert rows[1][4] == rows[1][7] == "'=1+1 & literal <b>"
        assert rows[1][6] == "'=1+1"
    else:
        row = json.loads(result.content)[0]
        assert row['content'] == row['explanation'] == value
        assert row['answer'] == '=1+1'
