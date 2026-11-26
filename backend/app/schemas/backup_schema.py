"""备份相关 Schema."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class BackupResponse(BaseModel):
    """备份记录响应。

    仅暴露文件名而非服务器绝对路径（信息脱敏）。
    """

    id: int
    filename: str = Field(description="备份文件名")
    backup_format: Literal["package_v1", "legacy_sql_gzip"]
    includes_assets: bool
    sha256: str | None = None
    verification_state: Literal[
        "verified", "checksum_recorded", "unverified", "missing", "corrupt"
    ] = "unverified"
    size_kb: int
    note: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}

    @classmethod
    def from_record(
        cls,
        record,
        *,
        filename: str,
        backup_format: Literal["package_v1", "legacy_sql_gzip"],
        includes_assets: bool,
        sha256: str | None = None,
        verification_state: Literal[
            "verified", "checksum_recorded", "unverified", "missing", "corrupt"
        ] = "unverified",
    ) -> "BackupResponse":
        """从已安全识别的 ORM 记录构建脱敏响应。"""
        return cls(
            id=record.id,
            filename=filename,
            backup_format=backup_format,
            includes_assets=includes_assets,
            sha256=sha256,
            verification_state=verification_state,
            size_kb=record.size_kb,
            note=record.note,
            created_at=record.created_at,
        )


class BackupCreateRequest(BaseModel):
    """创建备份请求。"""

    note: str = Field(default="", description="备份备注")


class BackupRestoreResponse(BaseModel):
    """还原结果响应。"""

    backup_id: int = Field(..., description="还原的备份 ID")
    operation_id: str = Field(..., description="恢复操作标识")
    snapshot_id: str = Field(..., description="恢复前快照的安全相对标识")
    source_sha256: str = Field(..., description="恢复源的 SHA-256")
    backup_format: Literal["package_v1", "legacy_sql_gzip"]
    restored_asset_count: int = 0
    reused_asset_count: int = 0
    rolled_back: bool = False
    validation: "RestoreValidationResponse"
    message: str = Field(default="还原成功", description="结果消息")


class RestoreValidationResponse(BaseModel):
    """恢复候选的校验摘要。"""

    integrity: str
    foreign_key_violations: int
    revision: str
    table_count: int
    asset_count: int
