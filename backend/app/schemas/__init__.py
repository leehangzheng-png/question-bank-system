"""题库管理系统 - Pydantic Schema 包."""

from app.schemas.common import ApiResponse, PaginatedData, PaginatedResponse
from app.schemas.subject import (
    SubjectCreate,
    SubjectUpdate,
    SubjectResponse,
    SubjectTreeNode,
)
from app.schemas.tag import TagCreate, TagUpdate, TagResponse
from app.schemas.question import (
    QuestionCreate,
    QuestionUpdate,
    QuestionResponse,
    QuestionListResponse,
    QuestionSearchParams,
    QuestionBatchDelete,
)

__all__ = [
    "ApiResponse",
    "PaginatedData",
    "PaginatedResponse",
    "SubjectCreate",
    "SubjectUpdate",
    "SubjectResponse",
    "SubjectTreeNode",
    "TagCreate",
    "TagUpdate",
    "TagResponse",
    "QuestionCreate",
    "QuestionUpdate",
    "QuestionResponse",
    "QuestionListResponse",
    "QuestionSearchParams",
    "QuestionBatchDelete",
]
