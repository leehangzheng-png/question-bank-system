"""收藏夹 / 收藏题目的请求与响应契约。"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

FolderName = Annotated[str, Field(min_length=1, max_length=50)]
NoteText = Annotated[str, Field(max_length=500)]


class FolderCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: FolderName
    note: NoteText | None = None


class FolderUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: FolderName | None = None
    note: NoteText | None = None
    sort: int | None = Field(default=None, ge=0, le=100000)


class FolderView(BaseModel):
    id: int
    name: str
    note: str | None = None
    sort: int
    items_count: int
    created_at: datetime
    updated_at: datetime


class ItemCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    folder_id: int = Field(gt=0)
    question_id: int = Field(gt=0)
    note: NoteText | None = None


class ItemUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    note: NoteText | None = None
    sort: int | None = Field(default=None, ge=0, le=100000)


class ItemRemove(BaseModel):
    model_config = ConfigDict(extra='forbid')
    folder_id: int = Field(gt=0)
    question_id: int = Field(gt=0)


class ReorderRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    folder_id: int = Field(gt=0)
    item_ids: list[int] = Field(min_length=1, max_length=2000)


class ItemView(BaseModel):
    """夹内题目：收藏信息 + 题目展示字段（主页/组卷同款渲染）。"""

    id: int
    folder_id: int
    question_id: int
    note: str | None = None
    sort: int
    created_at: datetime
    type: int
    content: str
    options: list[str] | None = None
    images: list[str] | None = None
    difficulty: int
    answer_status: Literal['unknown', 'confirmed']
    subject_name: str | None = None


class FavoriteStatus(BaseModel):
    question_id: int
    folder_ids: list[int]

class FolderShareCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    password: str | None = Field(default=None, max_length=50)
    expire_hours: int | None = Field(default=None, ge=1, le=720)


class FolderShareView(BaseModel):
    token: str
    url: str
    password_protected: bool
    expires_at: datetime | None = None


class PublicFolderMeta(BaseModel):
    name: str
    note: str | None = None
    count: int
    password_protected: bool
    expires_at: datetime | None = None
    need_password: bool = False


class FolderShareVerify(BaseModel):
    model_config = ConfigDict(extra='forbid')
    password: str | None = None


class FolderShareAccess(BaseModel):
    access_token: str
    expires_in: int


class SharedFolderItem(BaseModel):
    id: int
    question_id: int
    type: int
    type_name: str
    content: str
    options: list[str] | None = None
    images: list[str] | None = None
    note: str | None = None
    difficulty: int
    answer: str | None = None
    explanation: str | None = None
