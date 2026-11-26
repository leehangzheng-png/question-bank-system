"""Public settings and HTTP input contracts for ordinary export tasks."""
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from app.config import Settings


def test_budget_defaults_and_positive_validation():
    defaults = Settings(_env_file=None)
    expected = {
        'MAX_EXPORT_QUESTIONS': 500,
        'EXPORT_TASK_MAX_ACTIVE': 20,
        'EXPORT_TASK_MAX_ACTIVE_PER_USER': 3,
        'EXPORT_TASK_QUEUE_TTL_SECONDS': 1800,
        'EXPORT_TASK_TIMEOUT_SECONDS': 120,
        'EXPORT_TASK_BATCH_SIZE': 100,
        'EXPORT_TASK_MEMORY_MB': 1024,
        'EXPORT_TASK_INPUT_MB': 32,
        'EXPORT_TASK_IMAGES_MB': 256,
        'EXPORT_TASK_OUTPUT_MB': 128,
        'EXPORT_TASK_DISK_MB': 1024,
        'EXPORT_TASK_RESULT_TTL_SECONDS': 86400,
        'EXPORT_TASK_RECORD_TTL_SECONDS': 604800,
    }
    for name, value in expected.items():
        assert getattr(defaults, name, None) == value, name
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{name: 0})


@pytest.mark.asyncio
async def test_selected_empty_is_invalid():
    from app.schemas.export_task import ExportSelection

    app = FastAPI()

    @app.post('/selection')
    async def accept(selection: ExportSelection):
        return selection.model_dump()

    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://contract') as client:
        invalid = await client.post('/selection', json={'scope': 'selected', 'question_ids': []})
        assert invalid.status_code == 422
        valid = await client.post('/selection', json={'scope': 'selected', 'question_ids': [1]})
        assert valid.status_code == 200
        assert valid.json()['question_ids'] == [1]


def test_task_payload_requires_uuid_and_format():
    from app.schemas.export_task import ExportTaskInput
    with pytest.raises(ValidationError) as error:
        ExportTaskInput.model_validate({'request_id': 'bad', 'format': 'exe', 'selection': {'scope': 'all'}})
    assert {tuple(item['loc']) for item in error.value.errors()} >= {('request_id',), ('format',)}
    valid = ExportTaskInput.model_validate({'request_id': '00000000-0000-0000-0000-000000000001', 'format': 'csv', 'selection': {'scope': 'all'}})
    assert valid.request_id.hex == '00000000000000000000000000000001'


def test_task_directory_must_be_private(tmp_path):
    for path in (tmp_path, tmp_path / 'uploads' / 'tasks', tmp_path / 'backups'):
        config = Settings(_env_file=None, UPLOAD_DIR=str(tmp_path/'uploads'), BACKUP_DIR=str(tmp_path/'backups'), EXPORT_TASK_DIR=str(path))
        with pytest.raises(ValueError):
            getattr(config, 'export_task_dir_path', None)


def test_worker_contract_round_trip_preserves_limits(tmp_path):
    from datetime import datetime
    from app.services.export_tasks.contracts import ExportTaskClaim, ExportTaskLimits, ExportProgress, WorkerSpec
    claim = ExportTaskClaim(task_id='a'*32, claim_token='b'*32, user_id=1, username='test', question_ids=(1,2), format='csv', watermark=True, runtime_generation='c'*32, started_at=datetime(2026,10,4))
    limits = ExportTaskLimits.from_settings(Settings(_env_file=None))
    spec = WorkerSpec(claim=claim, work_dir=tmp_path/'task', upload_root=tmp_path/'uploads', database_config={'url':'test-only'}, limits=limits)
    decoded = WorkerSpec.model_validate_json(spec.model_dump_json())
    assert decoded.claim.question_ids == (1,2)
    assert decoded.limits.memory_bytes == 1024 * 1024 * 1024
    assert decoded.limits.input_bytes == 32 * 1024 * 1024
    assert decoded.limits.timeout_seconds == 120
    with pytest.raises(ValidationError):
        ExportProgress(phase='reading', processed_count=3, total_count=2)


@pytest.mark.asyncio
@pytest.mark.parametrize('selection', [
    {'scope':'selected','question_ids':[True]},
    {'scope':'selected','question_ids':[1],'filters':{}},
    {'scope':'all','question_ids':[]},
    {'scope':'filtered','filters':{'unknown':1}},
    {'scope':'filtered'},
])
async def test_existing_strict_scope_rules_reject_ambiguous_inputs(selection):
    from app.schemas.export_task import ExportSelection
    app = FastAPI()
    @app.post('/selection')
    async def accept(body: ExportSelection):
        return body.model_dump()
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://contract') as client:
        response = await client.post('/selection', json=selection)
        assert response.status_code == 422
