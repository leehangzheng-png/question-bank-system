"""通用 Schema — 统一响应格式与分页。"""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class ApiResponse(BaseModel, Generic[T]):
    """统一 API 响应格式。

    所有接口均返回此格式:
        {"code": 0, "msg": "成功", "data": ...}
    """

    code: int = Field(default=0, description="状态码，0 表示成功")
    msg: str = Field(default="成功", description="消息")
    data: T | None = Field(default=None, description="数据载荷")

    @classmethod
    def ok(cls, data: T = None, msg: str = "成功") -> "ApiResponse[T]":
        """快速构造成功响应。"""
        return cls(code=0, msg=msg, data=data)

    @classmethod
    def fail(cls, code: int, msg: str, data: T = None) -> "ApiResponse[T]":
        """快速构造失败响应。"""
        return cls(code=code, msg=msg, data=data)


class PaginatedData(BaseModel, Generic[T]):
    """分页数据结构。"""

    items: list[T] = Field(default_factory=list, description="数据列表")
    total: int = Field(default=0, description="总记录数")
    page: int = Field(default=1, description="当前页码")
    page_size: int = Field(default=20, description="每页条数")


class PaginatedResponse(ApiResponse[PaginatedData[T]], Generic[T]):
    """分页响应。"""
    pass
