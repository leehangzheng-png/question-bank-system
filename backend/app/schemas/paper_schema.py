"""试卷写入合同：严格编号、有限分数、显式清空及乐观版本。"""
from __future__ import annotations
from datetime import datetime
from typing import Annotated, Any, Literal
from pydantic import BaseModel, Field, model_validator

PositiveId = Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]


class PaperContract(BaseModel):
    model_config = {'extra': 'forbid'}

    @model_validator(mode='after')
    def validate_fields(self):
        if 'title' in self.model_fields_set:
            title = getattr(self, 'title', None)
            if title is None or not title.strip():
                raise ValueError('试卷标题不能为空')
            self.title = title.strip()
        for name in ('question_ids_order', 'items'):
            if name not in self.model_fields_set:
                continue
            items = getattr(self, name)
            if items is None:
                raise ValueError('题单不能为null；清空请提交[]')
            if len({item.qid for item in items}) != len(items):
                raise ValueError('试卷题目不能重复')
        return self


class QuestionScoreItem(PaperContract):
    qid: PositiveId
    score: float = Field(default=5.0, strict=True, ge=0, le=100, allow_inf_nan=False)


class PaperCreate(PaperContract):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = None
    question_ids_order: list[QuestionScoreItem] = Field(default_factory=list, max_length=100)
    time_limit_minutes: int | None = Field(default=None, strict=True, ge=1, le=480)


class VersionedRequest(PaperContract):
    # Checked after ownership lookup, preserving indistinguishable foreign/missing 404s.
    version: PositiveId | None = None


class PaperUpdate(VersionedRequest):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    question_ids_order: list[QuestionScoreItem] | None = Field(default=None, max_length=100)
    time_limit_minutes: int | None = Field(default=None, strict=True, ge=1, le=480)


class AddQuestionsRequest(VersionedRequest):
    items: list[QuestionScoreItem] = Field(min_length=1, max_length=100)


class ReorderQuestionsRequest(VersionedRequest):
    items: list[QuestionScoreItem] = Field(max_length=100)


class RemoveQuestionsRequest(VersionedRequest):
    qids: list[PositiveId] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def unique_qids(self):
        if len(set(self.qids)) != len(self.qids):
            raise ValueError('题号不能重复')
        return self


class PaperResponse(BaseModel):
    id: int
    title: str
    description: str | None = None
    question_count: int
    total_score: float
    time_limit_minutes: int | None = None
    version: int
    created_at: datetime
    updated_at: datetime
    model_config = {'from_attributes': True}


class PaperDetailResponse(PaperResponse):
    questions: list[dict] = Field(default_factory=list)


class PaperExportRequest(BaseModel):
    format: str
    include_answers: bool = False
    watermark: bool = True
    # 图片尺寸档位：小/中/大；不传时用 default（与预览、Word 导出同一套比例）
    image_scale: Literal["small", "medium", "large"] = "medium"

class PaperPreviewQuestion(BaseModel):
    """预览用的题目快照：与导出同一套字段，允许未保存的编辑。"""

    content: str = ""
    options: list[str] | None = None
    images: list[str] | None = None
    answer: Any = None
    explanation: str | None = None
    type: int = 1
    score: float = 3


class PaperPreviewRequest(BaseModel):
    """按当前编辑内容渲染预览页（与导出同一套排版，确保所见即所得）。"""

    title: str = "未命名试卷"
    total_score: float = 0
    time_limit_minutes: int | None = None
    image_scale: Literal["small", "medium", "large"] = "medium"
    questions: list[PaperPreviewQuestion] = Field(default_factory=list, max_length=200)