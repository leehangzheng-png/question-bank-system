"""科目 Schema — 创建/更新/响应/树节点。"""

from __future__ import annotations

from datetime import datetime

from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SubjectId = Annotated[int, Field(strict=True, gt=0, le=9223372036854775807)]
SubjectSort = Annotated[int, Field(strict=True, ge=-2147483648, le=2147483647)]


class SubjectWrite(BaseModel):
    model_config = ConfigDict(extra='forbid')

    @field_validator('name', check_fields=False)
    @classmethod
    def nonblank_name(cls, value):
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError('科目名称不能为空')
        return value


class SubjectCreate(SubjectWrite):
    """创建科目请求。"""

    name: str = Field(..., min_length=1, max_length=100, description="科目名称")
    parent_id: SubjectId | None = Field(default=None, description="父科目 ID，空为根节点")
    sort: SubjectSort = Field(default=0, description="排序序号")


class SubjectUpdate(SubjectWrite):
    """更新科目请求。"""

    name: str | None = Field(default=None, min_length=1, max_length=100, description="科目名称")
    parent_id: SubjectId | None = Field(default=None, description="父科目 ID")
    sort: SubjectSort | None = Field(default=None, description="排序序号")

    @model_validator(mode='after')
    def reject_null_required_fields(self):
        if any(field in self.model_fields_set and getattr(self, field) is None for field in ('name', 'sort')):
            raise ValueError('科目名称和排序不能为null')
        return self


class SubjectResponse(BaseModel):
    """科目响应。"""

    id: int
    name: str
    parent_id: int | None
    sort: int
    created_at: datetime

    model_config = {"from_attributes": True}


class SubjectTreeNode(BaseModel):
    """科目树节点（含子节点递归）。"""

    id: int
    name: str
    parent_id: int | None
    sort: int
    created_at: datetime
    question_count: int = Field(default=0, description="该科目下题目数（不含子科目）")
    children: list["SubjectTreeNode"] = Field(default_factory=list)

    model_config = {"from_attributes": True}
