"""Strict analysis output and public batch input contracts."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

PositiveId = Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]
Point = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100)]
TagName = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=50)]


class AnalysisSuggestion(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    knowledge_points: list[Point] = Field(max_length=5)
    suggested_tags: list[TagName] = Field(max_length=4)
    suggested_subject: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=100)]
    difficulty_assessment: Annotated[int, Field(strict=True, ge=1, le=5)]

    @field_validator("knowledge_points", "suggested_tags")
    @classmethod
    def unique_labels(cls, values):
        if len(values) != len(set(values)) or any(any(ord(ch) < 32 for ch in value) for value in values):
            raise ValueError("Labels must be distinct and contain no control characters")
        return values


class AnalyzeResult(AnalysisSuggestion):
    question_id: PositiveId


class BatchAnalyzeRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    question_ids: list[PositiveId] = Field(min_length=1, max_length=20)
    apply: bool = False
    request_id: Annotated[UUID, Field(strict=False)] | None = None
    subject_policy: Literal["preserve"] = "preserve"

    @field_validator("question_ids")
    @classmethod
    def unique_ids(cls, values):
        if len(values) != len(set(values)):
            raise ValueError("题目ID不能重复")
        return values

    @model_validator(mode="after")
    def apply_requires_identity(self):
        if self.apply and self.request_id is None:
            raise ValueError("应用建议必须携带固定的request_id，重试沿用原值")
        return self


class BatchAnalyzeResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    results: list[AnalyzeResult] = Field(min_length=1, max_length=20)
    applied_tags: int = Field(default=0, ge=0, le=80)
    applied_subjects: Literal[0] = 0
    request_id: str | None = None
