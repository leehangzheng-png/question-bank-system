"""Version 1 interchange contracts; IDs are local to the package."""
from typing import Annotated, Any, Literal
import json

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.schemas.question import QuestionCreate
from app.services.image_references import image_references_error
from app.services.question_image_fields import answer_source_text

PositiveId = Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]
Digest = Annotated[str, StringConstraints(strict=True, pattern=r'^[0-9a-f]{64}$')]
Name = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=100)]
TagName = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=50)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class ExchangeSubject(StrictModel):
    id: PositiveId
    name: Name
    parent_id: PositiveId | None
    sort: Annotated[int, Field(ge=-2147483648, le=2147483647)]


class ExchangeAsset(StrictModel):
    sha256: Digest
    size: Annotated[int, Field(gt=0, le=30 * 1024 * 1024)]


class ExchangeQuestion(StrictModel):
    id: PositiveId
    type: Annotated[int, Field(ge=1, le=5)]
    subject_id: PositiveId
    difficulty: Annotated[int, Field(ge=1, le=5)]
    content: str
    options: list[str] | None
    answer: Any
    answer_status: Literal['unknown', 'confirmed']
    answer_review_original: Any
    explanation: str | None
    tags: list[TagName] = Field(max_length=10000)
    images: list[Digest] = Field(max_length=10000)

    @model_validator(mode='after')
    def validate_question(self):
        # Also cover exponent overflow parsed as infinity, and invalid Unicode
        # inside historical answer JSON, before any database/file operation.
        json.dumps(self.model_dump(), ensure_ascii=False, allow_nan=False).encode('utf-8')
        if not self.content.strip():
            raise ValueError('题干不能为空')
        if self.type in (1, 2) and (not self.options or not 2 <= len(self.options) <= 8
                or any(not option.strip() for option in self.options)):
            raise ValueError('选择题需要2至8个非空选项')
        if len(set(self.tags)) != len(self.tags) or any(not tag.strip() for tag in self.tags):
            raise ValueError('标签不能为空白或重复')
        if self.answer_status == 'unknown':
            if self.answer is not None:
                raise ValueError('未知答案必须保持null，原值放入answer_review_original')
        else:
            self.answer = QuestionCreate(type=self.type, subject_id=self.subject_id,
                difficulty=self.difficulty, content=self.content, options=self.options,
                answer=self.answer, explanation=self.explanation).answer
        fields = [('题干', self.content), ('解析', self.explanation or ''),
                  ('答案', answer_source_text(self.answer)),
                  ('历史答案', answer_source_text(self.answer_review_original))]
        fields.extend(('选项', option) for option in self.options or [])
        error = image_references_error(fields, len(self.images))
        if error:
            raise ValueError(error)
        return self


class ExchangeManifest(StrictModel):
    format: Literal['question-bank-exchange']
    version: Annotated[int, Field(ge=1, le=1)]
    subjects: list[ExchangeSubject] = Field(min_length=1, max_length=10000)
    questions: list[ExchangeQuestion] = Field(min_length=1, max_length=10000)
    assets: list[ExchangeAsset] = Field(max_length=10000)

    @model_validator(mode='after')
    def validate_references(self):
        subjects = {subject.id: subject for subject in self.subjects}
        if len(subjects) != len(self.subjects) or any(not s.name.strip() for s in self.subjects):
            raise ValueError('科目标识重复或名称为空')
        if len({q.id for q in self.questions}) != len(self.questions):
            raise ValueError('题目标识重复')
        if len({tag for q in self.questions for tag in q.tags}) > 10000:
            raise ValueError('标签数量超过10000')
        digests = {asset.sha256 for asset in self.assets}
        if len(digests) != len(self.assets):
            raise ValueError('图片清单重复')
        used_subjects, used_assets = set(), set()
        for question in self.questions:
            path = set()
            current = question.subject_id
            while current is not None:
                if current in path or current not in subjects or len(path) >= 32:
                    raise ValueError('科目引用不存在、成环或超过32层')
                path.add(current)
                current = subjects[current].parent_id
            used_subjects.update(path)
            used_assets.update(question.images)
        if used_subjects != set(subjects) or used_assets != digests:
            raise ValueError('科目或图片清单与实际引用不一致')
        return self


class ExchangePreview(StrictModel):
    filename: str
    source_fingerprint: Digest
    question_count: int
    subject_count: int
    tag_count: int
    image_count: int
    unknown_count: int
