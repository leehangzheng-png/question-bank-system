"""AI 语义搜索 API — 自然语言搜索题目。

支持两种模式：
1. AI Embedding + 余弦相似度（需要 EMBEDDING_API_KEY）
2. 关键词匹配降级（无 API Key 时自动使用）
"""

from fastapi import APIRouter, Depends, Request
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.database import async_session_factory
from app.dependencies import AIIdentity, get_ai_identity
from app.limiter import limiter
from app.services.semantic_search_service import search_questions
from app.schemas.common import ApiResponse
from app.services.embedding_service import embedding_service
from app.schemas.question_filter import Rating
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)


class SearchTag(BaseModel):
    id: int
    name: str


class SemanticSearchResult(BaseModel):
    """语义搜索结果项。"""
    question_id: int
    content: str
    score: float  # 0-1 相似度
    type: int
    difficulty: int
    content_hash: str | None = None
    subject_id: int
    answer_status: Literal['unknown', 'confirmed']
    images: list[str]
    tags: list[SearchTag]


class SemanticSearchRequest(BaseModel):
    """语义搜索请求体。"""
    model_config = ConfigDict(strict=True, extra='forbid')
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=500)]
    top_k: int = Field(default=10, ge=1, le=100, description="返回结果数")
    subject_id: int | None = Field(default=None, gt=0, le=9223372036854775807, description="科目筛选")
    type: int | None = Field(default=None, ge=1, le=5, description="题型筛选")
    difficulty: Rating | Annotated[list[Rating], Field(max_length=5)] | None = None
    tag_ids: Annotated[list[Annotated[int, Field(gt=0, le=9223372036854775807)]], Field(max_length=100)] | None = None
    answer_status: Literal['unknown', 'confirmed'] | None = None


@router.post("/", response_model=ApiResponse[list[SemanticSearchResult]])
@limiter.limit("30/minute")
async def semantic_search(
    request: Request,
    body: SemanticSearchRequest,
    current_user: AIIdentity = Depends(get_ai_identity),
):
    """自然语言语义搜索题目。

    用自然语言描述搜索意图，返回语义相关度排序的题目列表。

    Example:
        POST /api/v1/semantic-search
        {"query": "关于二次函数极值的问题", "top_k": 10}

    若无 EMBEDDING_API_KEY，自动降级为关键词匹配。
    """
    results, message = await search_questions(async_session_factory, embedding_service, body)
    return ApiResponse.ok(data=[SemanticSearchResult(**row) for row in results], msg=message)
