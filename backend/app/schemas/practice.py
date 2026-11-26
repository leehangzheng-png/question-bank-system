"""Shared HTTP/service contracts for practice inputs."""
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

PracticeMode = Literal['random', 'sequential', 'wrong_book']
PositiveId = Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]
QuestionType = Annotated[int, Field(strict=True, ge=1, le=5)]


class PracticeFilters(BaseModel):
    model_config = ConfigDict(extra='forbid')

    subject_id: PositiveId | None = None
    # 章节 = 所选科目下的叶子科目；多选之间为 OR，未选表示该科目全部章节。
    chapter_ids: list[PositiveId] = Field(default_factory=list, max_length=200)
    type: QuestionType | None = None
    difficulty: QuestionType | None = None
    tag_ids: list[PositiveId] = Field(default_factory=list, max_length=100)
    # 收藏夹筛选（服务端按当前用户校验，客户端不能借它读别人的收藏）
    favorite_folder_ids: list[PositiveId] = Field(default_factory=list, max_length=100)
    count: Annotated[int, Field(strict=True, ge=1, le=100)] = 20


class StartPracticeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    mode: PracticeMode = 'random'
    filters: PracticeFilters | None = None


class SubmitAnswerRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    question_id: PositiveId
    answer: Any = Field(...)
    submission_id: UUID | None = None
    time_spent_ms: Annotated[int, Field(strict=True, ge=0, le=2147483647)] = 0


class PracticeGradeSnapshot(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    is_correct: bool
    correct_answer: Any
    user_answer: Any
    explanation: str
    images: list[str]
