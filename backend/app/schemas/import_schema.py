"""导入相关 Schema."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Annotated, Literal

from pydantic import BaseModel, Field, model_validator

PositiveId = Annotated[int, Field(strict=True, gt=0)]


class ImportTargets(BaseModel):
    subject_id: PositiveId | None = None
    tag_ids: list[PositiveId] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_tags(self):
        if len(set(self.tag_ids)) != len(self.tag_ids):
            raise ValueError("标签 ID 不得重复")
        return self


class FileDedupOptions(BaseModel):
    dedup_scope: Literal['global', 'subject'] = 'global'
    duplicate_policy: Literal['skip', 'keep'] = 'skip'


class FileImportSelection(ImportTargets, FileDedupOptions):
    selected_tokens: list[Annotated[str, Field(strict=True, pattern=r"^row_[1-9][0-9]*$")]] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_tokens(self):
        if len(set(self.selected_tokens)) != len(self.selected_tokens):
            raise ValueError("题目 token 不得重复")
        return self


class ParsedQuestionItem(BaseModel):
    """预览中的单条题目。"""

    token: str = Field(..., description="预览唯一标识")
    row: int = Field(..., description="在源文件中的行号")
    type: int = Field(..., description="题型")
    subject_id: int | None = Field(default=None, description="科目 ID")
    difficulty: int = Field(default=3, description="难度")
    content: str = Field(..., description="题目内容（截断）")
    content_full: str = Field(default="", description="完整内容")
    options: list[str] | None = Field(default=None, description="选项")
    answer: Any = Field(default=None, description="答案")
    explanation: str | None = Field(default=None, description="解析")
    image_count: int = Field(default=0, description="图片数量")
    content_hash: str = Field(default="", description="SHA256 哈希")
    is_duplicate: bool = Field(default=False, description="是否与已有题目重复")
    duplicate_of_row: int | None = None
    uncertain: bool = False
    image_urls: list[str] = Field(default_factory=list)
    image_error: str | None = None


class ImportPreviewResponse(BaseModel):
    """导入预览响应。"""

    filename: str = Field(..., description="文件名")
    format: str = Field(..., description="文件格式")
    source_fingerprint: str = Field(..., description="预览文件字节与解析设置的指纹")
    total_count: int = Field(..., description="总题目数")
    duplicate_count: int = Field(default=0, description="重复题目数")
    duplicates: list[str] = Field(default_factory=list, description="重复题目的 token 列表")
    parse_error_count: int = Field(default=0, description="解析失败的源行数")
    parse_errors: list[dict[str, Any]] = Field(default_factory=list, description="源行号和失败原因")
    items: list[ParsedQuestionItem] = Field(default_factory=list, description="预览题目列表")
    dedup_scope: Literal['global', 'subject'] = 'global'
    duplicate_policy: Literal['skip', 'keep'] = 'skip'


class ImportResultResponse(BaseModel):
    """导入结果响应。"""

    import_id: int = Field(..., description="导入记录 ID")
    filename: str = Field(..., description="文件名")
    format: str = Field(..., description="格式")
    total: int = Field(..., description="总条数")
    success: int = Field(..., description="成功数")
    fail: int = Field(..., description="失败数")
    duplicates_skipped: int | None = Field(default=0, description="跳过的重复数；历史未记录时为null")
    backup_id: int | None = None
    errors: list[dict[str, Any]] | None = Field(default_factory=list, description="失败题目行号和原因；历史未记录时为null")


class QuickImportQuestion(BaseModel):
    """快速导入的单条题目——携带用户在预览表中编辑后的数据。"""

    index: PositiveId
    type: int = Field(..., strict=True, ge=1, le=5, description="题型")
    difficulty: int = Field(default=3, strict=True, ge=1, le=5, description="难度")
    content: str = Field(..., min_length=1, description="题目内容")
    content_full: str = Field(default="", description="完整内容")
    options: list[str] | None = Field(default=None, description="选项")
    answer: Any = Field(..., description="答案")
    explanation: str | None = Field(default=None, description="解析")
    token: str = Field(default="", description="预览标识")
    answer_reviewed: bool = Field(default=False, strict=True, description="不确定答案已人工核验")


class QuickImportRequest(ImportTargets):
    """快速导入请求——直接接受编辑后的题目数据，跳过 AI 重新解析。"""

    questions: list[QuickImportQuestion] = Field(..., min_length=1, max_length=100)


class ImportHistoryItem(BaseModel):
    """导入历史列表项。"""

    id: int
    filename: str
    format: str
    total_count: int
    success_count: int
    fail_count: int
    backup_id: int | None = None
    owner_id: int | None = None
    source_digest: str | None = None
    source_kind: str | None = None
    duplicates_skipped: int | None = None
    errors: list[dict[str, Any]] | None = None
    created_at: datetime

    model_config = {"from_attributes": True}
