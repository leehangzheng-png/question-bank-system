"""标签 Schema — 创建/更新/响应。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class TagCreate(BaseModel):
    """创建标签请求。"""

    name: str = Field(..., min_length=1, max_length=50, description="标签名称")


class TagUpdate(BaseModel):
    """更新标签请求。"""

    name: str = Field(..., min_length=1, max_length=50, description="标签名称")


class TagMergeRequest(BaseModel):
    """把 source 合并进 target 的请求。"""

    source_id: int = Field(..., strict=True, gt=0)
    target_id: int = Field(..., strict=True, gt=0)


class TagResponse(BaseModel):
    """标签响应。"""

    id: int
    name: str
    created_at: datetime

    model_config = {"from_attributes": True}
