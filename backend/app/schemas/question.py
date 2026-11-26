"""题目 Schema — 创建/更新/响应/搜索。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.tag import TagResponse
from app.services.answer_format import normalize_and_validate_answer_for_write, to_bool
from app.services.asset_paths import validate_image_reference


def _validate_images(images: list[str] | None) -> list[str] | None:
    if images is not None:
        for reference in images:
            validate_image_reference(reference)
    return images


class QuestionCreate(BaseModel):
    """创建题目请求。

    type: 1=单选 2=多选 3=判断 4=填空 5=简答
    """

    type: int = Field(..., strict=True, ge=1, le=5, description="题型: 1=单选 2=多选 3=判断 4=填空 5=简答")
    subject_id: int = Field(..., strict=True, gt=0, description="所属科目 ID")
    difficulty: int = Field(default=3, strict=True, ge=1, le=5, description="难度: 1-5")
    content: str = Field(..., min_length=1, description="题目内容")
    options: list[str] | None = Field(default=None, description="选项列表")
    answer: Any = Field(..., description="答案（写入前自动归一化，见 answer_format）")
    explanation: str | None = Field(default=None, description="答案解析")
    image_draft_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    images: list[str] | None = Field(default=None, description="图片路径列表")
    tag_ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(default_factory=list, description="关联标签 ID 列表")

    @field_validator("images")
    @classmethod
    def validate_images(cls, value: list[str] | None) -> list[str] | None:
        return _validate_images(value)

    @model_validator(mode="after")
    def validate_question(self) -> "QuestionCreate":
        """归一化答案格式，并按题型校验 options / answer。"""
        # 选择题必须有选项
        if not self.content.strip():
            raise ValueError("题目内容不能为空白")
        if self.type in (1, 2) and (
            not self.options or not 2 <= len(self.options) <= 8
            or any(not option.strip() for option in self.options)
        ):
            raise ValueError("选择题需要2至8个非空选项")

        # 答案写入前归一化：
        # 判断题 "对"/"正确" → True；多选 "A,C" / "AC" → ["A","C"]；单选 "a" → "A"
        self.answer = normalize_and_validate_answer_for_write(self.answer, self.type, self.options)

        # 单选答案必须为字符串（字母或选项文本）
        if self.type == 1 and not isinstance(self.answer, str):
            raise ValueError("单选题答案必须为字符串")

        # 多选答案归一化后必须是列表，且不能为空
        if self.type == 2:
            if not isinstance(self.answer, list) or not self.answer:
                raise ValueError("多选题答案必须为非空数组，如 [\"A\", \"C\"]")

        # 判断题答案必须可解析为正误
        if self.type == 3 and to_bool(self.answer) is None:
            raise ValueError("判断题答案必须为 正确/错误 或可识别的等价写法")

        return self


class QuestionUpdate(BaseModel):
    """更新题目请求。"""

    type: int | None = Field(default=None, strict=True, ge=1, le=5, description="题型")
    subject_id: int | None = Field(default=None, strict=True, gt=0, description="所属科目 ID")
    difficulty: int | None = Field(default=None, strict=True, ge=1, le=5, description="难度")
    content: str | None = Field(default=None, min_length=1, description="题目内容")
    options: list[str] | None = Field(default=None, description="选项列表")
    answer: Any | None = Field(default=None, description="答案")
    explanation: str | None = Field(default=None, description="答案解析")
    image_draft_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    images: list[str] | None = Field(default=None, description="图片路径列表")
    tag_ids: list[Annotated[int, Field(strict=True, gt=0)]] | None = Field(default=None, description="关联标签 ID 列表")

    @field_validator("images")
    @classmethod
    def validate_images(cls, value: list[str] | None) -> list[str] | None:
        return _validate_images(value)


class QuestionResponse(BaseModel):
    """题目响应（含关联数据）。"""

    id: int
    type: int
    subject_id: int
    difficulty: int
    content: str
    options: list[str] | None = None
    answer: Any
    answer_status: Literal['unknown', 'confirmed']
    answer_review_original: Any = None
    explanation: str | None = None
    images: list[str] | None = None
    image_revision: int = 0
    created_at: datetime
    updated_at: datetime
    subject_name: str | None = Field(default=None, description="科目名称")
    tags: list["TagResponse"] = Field(default_factory=list, description="关联标签")

    model_config = {"from_attributes": True}


class QuestionListResponse(BaseModel):
    """题目列表响应（不含完整内容，用于列表展示）。"""

    id: int
    type: int
    subject_id: int
    difficulty: int
    content: str
    # 仅在 with_detail=true 时返回（组卷等需要看全题的场景）；默认 None 保持列表轻量
    options: list[str] | None = None
    # 与 options 同一规则：组卷卡片要按题面里的 {{img:N}} 原位显示原图
    images: list[str] | None = None
    answer: Any
    answer_status: Literal['unknown', 'confirmed']
    image_revision: int = 0
    created_at: datetime
    updated_at: datetime
    subject_name: str | None = None
    tag_names: list[str] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class QuestionSearchParams(BaseModel):
    """题目搜索/筛选参数。"""

    keyword: str | None = Field(default=None, description="搜索关键词（匹配题目内容）")
    type: int | None = Field(default=None, ge=1, le=5, description="题型筛选")
    subject_id: int | None = Field(default=None, description="科目筛选")
    difficulty: int | None = Field(default=None, ge=1, le=5, description="难度筛选")
    tag_id: int | None = Field(default=None, description="标签筛选")
    page: int = Field(default=1, ge=1, description="页码")
    page_size: int = Field(default=20, ge=1, le=100, description="每页条数")


class QuestionBatchDelete(BaseModel):
    """批量删除题目请求。"""

    model_config = ConfigDict(extra='forbid')

    ids: list[Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]] = Field(
        ..., min_length=1, description="要删除的题目 ID 列表")
