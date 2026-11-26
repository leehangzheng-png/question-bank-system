"""Real HTTP failure/success contracts, isolated DBs and protected task workers."""
from sqlalchemy import update
import pytest

from app.models.question import Question
from tests.test_paper_integrity import paper_db, paper_snapshot
from tests.export_task_support import export_db
from tests.test_export_task_api import task_client, headers, body
from tests.test_export_task_integration import terminal
from io import BytesIO
from docx import Document
import fitz


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['docx', 'pdf'])
@pytest.mark.parametrize('content,status', [(r'$\unknown{x}$', 422), ('$' + 'x' * 4097 + '$', 413)], ids=['unknown', 'budget'])
async def test_paper_invalid_formula_is_explicit_4xx_without_mutation(paper_db, format, content, status):
    client, maker, ids = paper_db
    async with maker.begin() as db:
        await db.execute(update(Question).where(Question.id == ids['qids'][0]).values(content=content))
    before = await paper_snapshot(maker)
    result = await client.post(f'/api/papers/{ids["paper"]}/export', json={'format': format, 'watermark': False})
    assert result.status_code == status, result.text
    assert '公式' in result.json()['msg']
    assert 'content-disposition' not in result.headers
    assert await paper_snapshot(maker) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['docx', 'pdf'])
@pytest.mark.parametrize('content,code', [(r'$\unknown{x}$', 'formula_rendering'),
                                         ('$' + 'x' * 4097 + '$', 'formula_budget')], ids=['unknown', 'budget'])
async def test_task_invalid_formula_has_actionable_error_and_no_download(task_client, export_db, format, content, code):
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 1).values(content=content))
    created = await task_client.post('/api/v1/exports/tasks', headers=headers(),
        json=body(format=format, selection={'scope': 'selected', 'question_ids': [1]}))
    assert created.status_code == 202
    task_id = created.json()['data']['id']
    task = await terminal(task_client, task_id)
    assert task['status'] == 'failed' and task['error_code'] == code
    assert '公式' in task['error_message']
    assert task['can_download'] is False
    result = await task_client.get(f'/api/v1/exports/tasks/{task_id}/download', headers=headers())
    assert result.status_code == 409


def verify_download(data, format, formula_count):
    if format == 'docx':
        document = Document(BytesIO(data))
        assert len(document.inline_shapes) == formula_count
        assert all(shape._inline.docPr.get('descr', '').startswith('LaTeX: ') for shape in document.inline_shapes)
    else:
        with fitz.open(stream=data, filetype='pdf') as document:
            assert sum(len(page.get_image_info()) for page in document) == formula_count
            assert r'\frac' not in ''.join(page.get_text() for page in document)


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['docx', 'pdf'])
async def test_guarded_task_download_contains_actual_formula_artwork(task_client, export_db, format):
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 1).values(content=r'计算 $\frac{1}{2}$。'))
    response = await task_client.post('/api/v1/exports/tasks', headers=headers(),
        json=body(format=format, selection={'scope': 'selected', 'question_ids': [1]}))
    assert response.status_code == 202
    task_id = response.json()['data']['id']
    assert (await terminal(task_client, task_id))['status'] == 'succeeded'
    result = await task_client.get(f'/api/v1/exports/tasks/{task_id}/download', headers=headers())
    assert result.status_code == 200
    verify_download(result.content, format, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['docx', 'pdf'])
async def test_paper_api_download_has_stem_answer_and_explanation_formulas(paper_db, format):
    client, maker, ids = paper_db
    async with maker.begin() as db:
        await db.execute(update(Question).where(Question.id == ids['qids'][0]).values(
            type=5, content=r'计算 $\frac{1}{2}+1$。', answer=r'$\frac{3}{2}$', explanation=r'$$x^{2}+1$$'))
    before = await paper_snapshot(maker)
    result = await client.post(f'/api/papers/{ids["paper"]}/export',
        json={'format': format, 'include_answers': True, 'watermark': False})
    assert result.status_code == 200, result.text
    verify_download(result.content, format, 3)
    assert await paper_snapshot(maker) == before
