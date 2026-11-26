"""Explicit read-only snapshots and actual worker output; no app startup or real DB."""
import asyncio
import base64
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4
import pytest
from sqlalchemy import delete, text, update
from sqlalchemy.exc import OperationalError
from app.config import settings
from app.models.question import Question
from app.services.export_tasks.contracts import ExportTaskClaim, ExportTaskLimits, WorkerSpec
from app.services.export_tasks.files import ExportTaskFiles, file_digest
from app.services.export_tasks.runtime import ExportProcessRuntime
from tests.export_task_support import export_db


def make_spec(export_db, tmp_path, format='json', ids=(1, 2), **limits):
    budget = ExportTaskLimits.from_settings(settings).model_copy(update=limits)
    files = ExportTaskFiles(tmp_path / 'private', budget)
    generation = files.initialize()
    claim = ExportTaskClaim(task_id=uuid4().hex, claim_token=uuid4().hex,
        user_id=1, username='测试用户', question_ids=ids, format=format, watermark=True,
        runtime_generation=generation, started_at=datetime.now(timezone.utc).replace(tzinfo=None))
    work_dir = files.prepare(claim)
    uploads = tmp_path / 'uploads'
    uploads.mkdir(exist_ok=True)
    return WorkerSpec(claim=claim, work_dir=work_dir, upload_root=uploads,
        database_config={'db_type': 'sqlite', 'sqlite_path': str(export_db.path)}, limits=budget)


async def run_real(spec):
    runtime = ExportProcessRuntime(spec.work_dir.parent, spec.limits)
    runtime.acquire_instance_lock()
    handle = None
    try:
        handle = await runtime.start(spec, asyncio.get_running_loop().time() + 30)
        async with asyncio.timeout(30):
            return await runtime.wait(handle)
    finally:
        if handle is not None and handle.process.returncode is None:
            await runtime.stop(handle, 'test_cleanup')
        runtime.close()


@pytest.mark.asyncio
async def test_deleted_selected_question_fails_whole_task(export_db, tmp_path):
    spec = make_spec(export_db, tmp_path)
    async with export_db.factory.begin() as db:
        await db.execute(delete(Question).where(Question.id == 2))
    outcome = await run_real(spec)
    assert outcome.error_code == 'question_changed'
    assert outcome.result is None
    assert not (spec.work_dir / 'result.json.part').exists()


@pytest.mark.asyncio
async def test_missing_image_fails_before_publication(export_db, tmp_path):
    spec = make_spec(export_db, tmp_path, format='docx')
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 1).values(images=['q/1/missing.png']))
    outcome = await run_real(spec)
    assert outcome.error_code == 'image_unavailable'
    assert outcome.result is None
    assert not (spec.work_dir / 'result.docx.part').exists()


@pytest.mark.asyncio
async def test_read_only_write_attempt_is_rejected(export_db):
    from app.services.export_tasks.reader import readonly_engine
    engine = readonly_engine({'db_type': 'sqlite', 'sqlite_path': str(export_db.path)})
    try:
        async with engine.begin() as conn:
            with pytest.raises(OperationalError):
                await conn.execute(text("UPDATE questions SET content='unexpected write' WHERE id=1"))
        async with export_db.factory() as db:
            assert (await db.get(Question, 1)).content == '测试题 1'
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_snapshot_batches_do_not_mix_concurrent_updates_or_new_questions(export_db):
    from app.services.export_tasks.reader import read_export_batches
    with sqlite3.connect(export_db.path) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
    ids = tuple(range(1, 202))
    stream = read_export_batches({'db_type': 'sqlite', 'sqlite_path': str(export_db.path)}, ids, 100)
    first = await anext(stream)
    assert len(first) == 100
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 101).values(content='new version'))
        db.add(Question(id=999, type=1, subject_id=1, difficulty=3, content='新增题目', answer='A'))
    batches = [first] + [batch async for batch in stream]
    rows = [row for batch in batches for row in batch]
    assert [len(batch) for batch in batches] == [100, 100, 1]
    assert [row['id'] for row in rows] == list(ids)
    assert next(row for row in rows if row['id'] == 101)['content'] == '测试题 101'


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['docx', 'pptx'])
async def test_valid_webp_cannot_publish_a_successful_result_without_its_image(export_db, tmp_path, format):
    from io import BytesIO
    from PIL import Image
    from app.services.image_validation import validate_image
    spec = make_spec(export_db, tmp_path, format=format, ids=(1,))
    encoded = BytesIO()
    Image.new('RGB', (16, 16), 'red').save(encoded, format='WEBP')
    data = encoded.getvalue()
    assert validate_image(data) == 'webp'
    image = spec.upload_root / 'q/1/valid.webp'
    image.parent.mkdir(parents=True)
    image.write_bytes(data)
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 1).values(images=['q/1/valid.webp']))
    outcome = await run_real(spec)
    assert outcome.error_code == 'image_rendering'
    assert outcome.result is None
    assert not (spec.work_dir / f'result.{format}.part').exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', ['images', 'options'])
async def test_ppt_legacy_content_publishes_all_pictures_or_options(export_db, tmp_path, legacy):
    spec = make_spec(export_db, tmp_path, format='pptx', ids=(1,))
    values = {'options': list('ABCDEFGHI')}
    if legacy == 'images':
        image = spec.upload_root / 'q/1/pixel.png'
        image.parent.mkdir(parents=True)
        image.write_bytes(PNG)
        values = {'images': ['q/1/pixel.png'] * 4}
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 1).values(**values))
    outcome = await run_real(spec)
    assert outcome.exit_code == 0, outcome.error_code
    assert outcome.result is not None
    from pptx import Presentation
    presentation = Presentation(spec.work_dir / 'result.pptx.part')
    if legacy == 'images':
        pictures = [shape for slide in presentation.slides for shape in slide.shapes if shape.shape_type == 13]
        assert len(pictures) == 4 and all(shape.image.blob == PNG for shape in pictures)
    else:
        content = '\n'.join(shape.text for slide in presentation.slides for shape in slide.shapes if shape.has_text_frame)
        for label in 'ABCDEFGHI':
            assert content.count(label + '. ' + label) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('format', ['csv', 'json', 'xlsx', 'docx', 'pdf', 'pptx'])
async def test_real_worker_six_formats_keep_types_order_images_and_watermark(export_db, tmp_path, format):
    spec = make_spec(export_db, tmp_path, format=format, ids=(5, 3, 4, 2, 1))
    image = spec.upload_root / 'q/1/pixel.png'
    image.parent.mkdir(parents=True)
    image.write_bytes(PNG)
    answers = ['A', ['A', 'B'], True, ['甲'], '解答']
    async with export_db.factory.begin() as db:
        for index, answer in enumerate(answers, 1):
            await db.execute(update(Question).where(Question.id == index).values(
                type=index, content=f'中文题目 {index} $x^2+1$', answer=answer))
        await db.execute(update(Question).where(Question.id == 1).values(images=['q/1/pixel.png']))
    outcome = await run_real(spec)
    assert outcome.exit_code == 0, outcome.error_code
    assert outcome.result is not None
    partial = spec.work_dir / f'result.{format}.part'
    assert partial.stat().st_size == outcome.result.size_bytes
    assert file_digest(partial) == outcome.result.sha256
    assert not (spec.work_dir / f'result.{format}').exists()
    if format == 'json':
        rows = json.loads(partial.read_bytes())
        assert [row['id'] for row in rows] == [1, 2, 3, 4, 5]
        assert [row['answer'] for row in rows] == answers
        assert rows[0]['images'] == ['q/1/pixel.png']
    elif format == 'csv':
        import csv
        assert partial.read_bytes().startswith(b'\xef\xbb\xbf')
        with partial.open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.reader(stream))
        assert [row[0] for row in rows[1:]] == ['1', '2', '3', '4', '5']
        assert rows[3][6] == '正确'
    elif format == 'xlsx':
        import openpyxl
        with partial.open('rb') as stream:
            workbook = openpyxl.load_workbook(stream)
            assert workbook.active.freeze_panes == 'A2'
            assert workbook.active['E2'].value == '中文题目 1 $x^2+1$'
            workbook.close()
    elif format == 'docx':
        from docx import Document
        document = Document(partial)
        formulas = [shape for shape in document.inline_shapes if shape._inline.docPr.get('descr', '').startswith('LaTeX: ')]
        originals = [shape for shape in document.inline_shapes if not shape._inline.docPr.get('descr', '').startswith('LaTeX: ')]
        assert len(formulas) == 5 and len(originals) == 1
        assert all(shape._inline.docPr.get('descr') == 'LaTeX: x^2+1' for shape in formulas)
        from docx.oxml.ns import qn
        reference = originals[0]._inline.xpath('.//a:blip')[0].get(qn('r:embed'))
        assert document.part.related_parts[reference].blob == PNG
    elif format == 'pptx':
        from pptx import Presentation
        presentation = Presentation(partial)
        text_content = '\n'.join(shape.text for slide in presentation.slides for shape in slide.shapes if shape.has_text_frame)
        assert '中文题目 5' in text_content
        assert '测试用户' in text_content
        assert any(shape.shape_type == 13 for slide in presentation.slides for shape in slide.shapes)
    else:
        import fitz
        with fitz.open(partial) as document:
            assert document.page_count >= 5
            assert any(page.get_images() for page in document)


@pytest.mark.asyncio
@pytest.mark.parametrize('budget,expected', [('input', 'input_budget'), ('output', 'output_budget'), ('images', 'image_budget')])
async def test_worker_byte_budgets_fail_without_partial_success(export_db, tmp_path, budget, expected):
    limits = {'input_bytes': 4096} if budget == 'input' else {'output_bytes': 128} if budget == 'output' else {'images_bytes': 1}
    spec = make_spec(export_db, tmp_path, format='docx' if budget == 'images' else 'json', ids=(1,), **limits)
    if budget == 'input':
        async with export_db.factory.begin() as db:
            await db.execute(update(Question).where(Question.id == 1).values(content='x' * 5000))
    elif budget == 'images':
        image = spec.upload_root / 'q/1/pixel.png'
        image.parent.mkdir(parents=True)
        image.write_bytes(PNG)
        async with export_db.factory.begin() as db:
            await db.execute(update(Question).where(Question.id == 1).values(images=['q/1/pixel.png']))
    outcome = await run_real(spec)
    assert outcome.error_code == expected
    assert outcome.result is None
    assert not (spec.work_dir / f'result.{spec.claim.format}.part').exists()


@pytest.mark.asyncio
async def test_bad_image_fails_full_decode(export_db, tmp_path):
    spec = make_spec(export_db, tmp_path, format='docx', ids=(1,))
    image = spec.upload_root / 'q/1/pixel.png'
    image.parent.mkdir(parents=True)
    image.write_bytes(PNG[:-12])
    async with export_db.factory.begin() as db:
        await db.execute(update(Question).where(Question.id == 1).values(images=['q/1/pixel.png']))
    outcome = await run_real(spec)
    assert outcome.error_code == 'image_unavailable'
    assert outcome.result is None


@pytest.mark.asyncio
async def test_readonly_missing_database_never_creates_a_database(tmp_path):
    from app.services.export_tasks.reader import read_export_batches
    missing = tmp_path / 'missing.db'
    with pytest.raises(OperationalError):
        async for _ in read_export_batches({'db_type': 'sqlite', 'sqlite_path': str(missing)}, (1,), 100):
            pytest.fail('missing database yielded rows')
    assert not missing.exists()


@pytest.mark.asyncio
async def test_task_cancel_commits_while_export_snapshot_is_open(export_db):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.repositories.export_task_repo import ExportTaskRepository
    from app.schemas.export_task import ExportTaskInput
    from app.services.export_tasks.reader import read_export_batches, prepare_export_database
    engine = create_async_engine(f'sqlite+aiosqlite:///{export_db.path}', connect_args={'timeout': 0.1})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    await prepare_export_database(factory)
    repository = ExportTaskRepository(factory)
    stamp = datetime.now(timezone.utc).replace(tzinfo=None)
    body = ExportTaskInput(request_id=uuid4(), format='json', selection={'scope': 'selected', 'question_ids': [1, 2]})
    task = await repository.enqueue(1, 'test', body, (1, 2), 'a' * 32, stamp)
    stream = read_export_batches({'db_type': 'sqlite', 'sqlite_path': str(export_db.path)}, (1, 2), 1)
    try:
        await anext(stream)
        async with asyncio.timeout(1):
            assert (await repository.request_cancel(1, task.id, stamp)).status == 'cancelled'
    finally:
        await stream.aclose()
        await engine.dispose()


def test_image_deleted_between_resolution_and_copy_fails_whole_input(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from pathlib import Path
    from app.services.export_tasks.worker import append_input, WorkerFailure
    image = tmp_path / 'uploads/q/1/pixel.png'
    image.parent.mkdir(parents=True)
    image.write_bytes(PNG)
    work = tmp_path / 'worker'
    work.mkdir()
    spec = SimpleNamespace(work_dir=work, upload_root=tmp_path / 'uploads',
                           claim=SimpleNamespace(format='docx'),
                           limits=SimpleNamespace(input_bytes=4096, images_bytes=4096))
    original_open = Path.open
    def delete_before_open(path, mode='r', *args, **kwargs):
        if path == image and mode == 'rb':
            path.unlink()
        return original_open(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', delete_before_open)
    with pytest.raises(WorkerFailure) as error:
        append_input(spec, [{'images': ['q/1/pixel.png']}], 0, set(), 0)
    assert error.value.code == 'image_unavailable'
    assert not (work / 'images/q/1/pixel.png').exists()
