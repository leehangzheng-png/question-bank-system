"""Canonical, strict filters shared by question lists and ordinary exports."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

PositiveId = Annotated[StrictInt, Field(gt=0)]
Rating = Annotated[StrictInt, Field(ge=1, le=5)]


class QuestionFilter(BaseModel):
    model_config = ConfigDict(extra='forbid')
    keyword: str | None = Field(default=None, max_length=2000)
    type: Rating | None = None
    subject_id: PositiveId | None = None
    # 服务端由 subject_id 展开出的子树（含自身）。它不是对外契约的一部分：
    # 列表/练习/导出都在查询前重算，导出请求里客户端传来的值会被覆盖。
    subject_subtree_ids: list[PositiveId] | None = None
    difficulty: Rating | list[Rating] | None = None
    tag_ids: list[PositiveId] | None = None
    # 收藏夹筛选：只能筛「当前用户自己的」收藏夹，查询时由服务端注入 user_id
    favorite_folder_ids: list[PositiveId] | None = None
    answer_status: Literal['unknown', 'confirmed'] | None = None

    @model_validator(mode='after')
    def normalize_selections(self):
        # An empty multiselect means no filter, consistently with the list UI.
        if self.difficulty is not None:
            values = self.difficulty if isinstance(self.difficulty, list) else [self.difficulty]
            self.difficulty = sorted(set(values)) or None
        if self.tag_ids is not None:
            self.tag_ids = sorted(set(self.tag_ids)) or None
        if self.favorite_folder_ids is not None:
            self.favorite_folder_ids = sorted(set(self.favorite_folder_ids)) or None
        if self.subject_subtree_ids is not None:
            self.subject_subtree_ids = sorted(set(self.subject_subtree_ids)) or None
        self.keyword = self.keyword or None
        return self
