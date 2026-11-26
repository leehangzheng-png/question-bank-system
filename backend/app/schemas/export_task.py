"""Strict public contracts for ordinary question exports."""
from datetime import datetime
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, StrictBool, model_validator

ExportFormat = Literal['xlsx', 'csv', 'json', 'docx', 'pdf', 'pptx', 'qbank']
from app.schemas.question_filter import PositiveId, Rating, QuestionFilter

# Preserve the existing public import name while using the shared contract.
ExportFilters = QuestionFilter

class ExportSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    scope: Literal['all', 'filtered', 'selected']
    question_ids: list[PositiveId] | None = None
    filters: ExportFilters | None = None

    @model_validator(mode='after')
    def validate_scope(self):
        if self.scope == 'selected':
            if not self.question_ids or self.filters is not None:
                raise ValueError('勾选导出需要非空题目 ID，且不能同时提供筛选条件')
        elif self.scope == 'filtered':
            if self.filters is None or self.question_ids is not None:
                raise ValueError('筛选导出需要筛选条件，且不能同时提供题目 ID')
        elif self.question_ids is not None or self.filters is not None:
            raise ValueError('全部导出不能提供题目 ID 或筛选条件')
        return self


ExportTaskStatus = Literal['queued', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled', 'timed_out', 'expired']


class ExportTaskInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    format: ExportFormat
    selection: ExportSelection
    watermark: StrictBool = True


class LegacyExportInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    format: ExportFormat
    question_ids: list[PositiveId] | None = None
    filters: ExportFilters | None = None
    watermark: StrictBool = True

    @model_validator(mode='after')
    def reject_empty_or_ambiguous_selection(self):
        if self.question_ids is not None:
            if not self.question_ids or self.filters is not None:
                raise ValueError('勾选导出需要非空 ID，且不能同时提供筛选条件')
        return self


class ExportTaskView(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    status: ExportTaskStatus
    format: ExportFormat
    phase: str
    total_count: int
    processed_count: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    expires_at: datetime
    error_code: str | None = None
    error_message: str | None = None
    can_download: bool = False
