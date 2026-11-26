"""Validated process messages; no live database initialization at this seam."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.schemas.export_task import ExportFormat, PositiveId

ExportRow = dict[str, Any]
HexId = str


class Message(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class ExportTaskLimits(Message):
    max_questions: int = Field(gt=0)
    max_active: int = Field(gt=0)
    max_active_per_user: int = Field(gt=0)
    queue_ttl_seconds: int = Field(gt=0)
    timeout_seconds: int = Field(gt=0)
    batch_size: int = Field(gt=0)
    memory_bytes: int = Field(gt=0)
    input_bytes: int = Field(gt=0)
    images_bytes: int = Field(gt=0)
    output_bytes: int = Field(gt=0)
    disk_bytes: int = Field(gt=0)
    result_ttl_seconds: int = Field(gt=0)
    record_ttl_seconds: int = Field(gt=0)

    @classmethod
    def from_settings(cls, config):
        return cls(
            max_questions=config.MAX_EXPORT_QUESTIONS,
            max_active=config.EXPORT_TASK_MAX_ACTIVE,
            max_active_per_user=config.EXPORT_TASK_MAX_ACTIVE_PER_USER,
            queue_ttl_seconds=config.EXPORT_TASK_QUEUE_TTL_SECONDS,
            timeout_seconds=config.EXPORT_TASK_TIMEOUT_SECONDS,
            batch_size=config.EXPORT_TASK_BATCH_SIZE,
            memory_bytes=config.EXPORT_TASK_MEMORY_MB * 1024**2,
            input_bytes=config.EXPORT_TASK_INPUT_MB * 1024**2,
            images_bytes=config.EXPORT_TASK_IMAGES_MB * 1024**2,
            output_bytes=config.EXPORT_TASK_OUTPUT_MB * 1024**2,
            disk_bytes=config.EXPORT_TASK_DISK_MB * 1024**2,
            result_ttl_seconds=config.EXPORT_TASK_RESULT_TTL_SECONDS,
            record_ttl_seconds=config.EXPORT_TASK_RECORD_TTL_SECONDS,
        )


class ExportTaskClaim(Message):
    task_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    claim_token: str = Field(pattern=r'^[a-f0-9]{32}$')
    user_id: PositiveId
    username: str = Field(max_length=50)
    question_ids: tuple[PositiveId, ...] = Field(min_length=1)
    format: ExportFormat
    watermark: bool
    runtime_generation: str = Field(pattern=r'^[a-f0-9]{32}$')
    started_at: datetime


class ExportProgress(Message):
    phase: Literal['reading', 'rendering', 'finalizing']
    processed_count: int = Field(ge=0)
    total_count: int = Field(gt=0)

    @model_validator(mode='after')
    def valid_counts(self):
        if self.processed_count > self.total_count:
            raise ValueError('进度不能超过总题数')
        return self


class ExportResult(Message):
    relative_name: str = Field(max_length=255)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    content_type: str = Field(max_length=128)
    filename: str = Field(max_length=255)


class WorkerSpec(Message):
    claim: ExportTaskClaim
    work_dir: Path = Field(repr=False)
    upload_root: Path = Field(repr=False)
    database_config: dict[str, str] = Field(repr=False)
    limits: ExportTaskLimits


class WorkerOutcome(Message):
    exit_code: int
    result: ExportResult | None = None
    error_code: str | None = None


class WorkerIdentity(Message):
    pid: int = Field(gt=0)
    created_identity: str
    runtime_token: str = Field(pattern=r'^[a-f0-9]{32}$')


@dataclass
class WorkerHandle:
    identity: WorkerIdentity
    process: Any = None
    guard: Any = None
    progress: ExportProgress | None = None
    outcome_task: Any = None
