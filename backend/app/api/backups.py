"""备份管理 API — 创建、列表、还原、删除。

写操作（创建/还原/删除）要求管理员角色。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.database import get_db
from app.dependencies import (
    AdminIdentity,
    get_admin_identity_for_maintenance,
    get_admin_user,
)
from app.exceptions import NotFoundError
from app.models.user import User
from app.schemas.common import ApiResponse
from app.schemas.backup_schema import (
    BackupResponse,
    BackupCreateRequest,
    BackupRestoreResponse,
    RestoreValidationResponse,
)
from app.services.backup_service import backup_service
from app.api.route_commit import CommitRoute
from app.services.backup_package import (
    BackupPackageLimitError,
    BackupPackageOperationError,
    BackupPackageValidationError,
)
from app.services.maintenance_service import (
    BatchImportConflict,
    MaintenanceConflict,
    MaintenanceDrainTimeout,
    MaintenanceRejected,
)
from app.services.sqlite_restore import (
    RestoreRolledBackError,
    RestoreSwitchError,
    RestoreUnrecoverableError,
    RestoreValidationError,
)

router = APIRouter(route_class=CommitRoute)


async def _backup_response(record) -> BackupResponse:
    presentation = await asyncio.to_thread(backup_service.present, record)
    return BackupResponse.from_record(
        record,
        filename=presentation.filename,
        backup_format=presentation.backup_format,
        includes_assets=presentation.includes_assets,
        sha256=presentation.sha256,
        verification_state=presentation.verification_state,
    )


def _operation_conflict_response(message: str = "已有数据库操作正在执行") -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "code": "database_operation_in_progress",
            "msg": message,
            "data": None,
        },
    )


@router.post("/", response_model=ApiResponse[BackupResponse])
async def create_backup(
    body: BackupCreateRequest | None = None,
    current_user: User = Depends(get_admin_user),
):
    """创建数据库备份（需管理员）。

    Args:
        body: 可选备注。

    Returns:
        备份记录。
    """
    note = body.note if body else ""
    try:
        record = await backup_service.create(note=note)
    except BackupPackageLimitError as exc:
        raise HTTPException(
            status_code=413,
            detail="备份内容超过资源限制",
        ) from exc
    except BackupPackageValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail="备份内容或附件引用无效",
        ) from exc
    except BatchImportConflict:
        return _operation_conflict_response("批量导入进行中，请结束后再执行备份或恢复")
    except MaintenanceConflict:
        return _operation_conflict_response()
    except (
        MaintenanceRejected,
        MaintenanceDrainTimeout,
        BackupPackageOperationError,
        SQLAlchemyError,
        OSError,
    ) as exc:
        raise HTTPException(
            status_code=503,
            detail="备份创建暂不可用",
        ) from exc
    return ApiResponse.ok(
        data=await _backup_response(record),
        msg="备份创建成功",
    )


@router.get("/", response_model=ApiResponse[list[BackupResponse]])
async def list_backups(current_user: User = Depends(get_admin_user)):
    """获取所有备份记录（需管理员）。"""
    records = await backup_service.list_all()
    return ApiResponse.ok(data=[await _backup_response(record) for record in records])


@router.get("/{backup_id}", response_model=ApiResponse[BackupResponse])
async def get_backup(
    backup_id: int,
    current_user: User = Depends(get_admin_user),
):
    """获取单个备份记录详情（需管理员）。"""
    record = await backup_service.get_by_id(backup_id)
    if record is None:
        raise NotFoundError(f"备份不存在: id={backup_id}")
    return ApiResponse.ok(data=await _backup_response(record))


@router.post("/{backup_id}/verify", response_model=ApiResponse[BackupResponse])
async def verify_backup(
    backup_id: int,
    current_user: User = Depends(get_admin_user),
):
    """管理员显式复检备份文件，不执行恢复。"""

    del current_user
    try:
        await backup_service.verify(backup_id)
    except (BackupPackageOperationError, OSError) as exc:
        raise HTTPException(status_code=503, detail="备份校验暂不可用") from exc
    record = await backup_service.get_by_id(backup_id)
    if record is None:
        raise NotFoundError(f"备份不存在: id={backup_id}")
    return ApiResponse.ok(data=await _backup_response(record), msg="备份校验完成")


@router.post("/{backup_id}/restore", response_model=ApiResponse[BackupRestoreResponse])
async def restore_backup(
    backup_id: int,
    current_admin: AdminIdentity = Depends(get_admin_identity_for_maintenance),
):
    """从备份还原数据库（需管理员）。

    警告：此操作将覆盖当前数据库内容！

    Args:
        backup_id: 备份 ID。
    """
    del current_admin
    try:
        result = await backup_service.restore(backup_id)
    except BackupPackageLimitError as exc:
        raise HTTPException(
            status_code=413,
            detail="备份包超过资源限制",
        ) from exc
    except BackupPackageValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail="备份文件格式无效",
        ) from exc
    except RestoreValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=f"备份内容校验失败: {exc.reason}",
        ) from exc
    except BatchImportConflict:
        return _operation_conflict_response("批量导入进行中，请结束后再执行备份或恢复")
    except MaintenanceConflict:
        return _operation_conflict_response()
    except MaintenanceDrainTimeout as exc:
        raise HTTPException(status_code=503, detail="无法在时限内进入维护窗口") from exc
    except (BackupPackageOperationError, OSError) as exc:
        raise HTTPException(
            status_code=503,
            detail="备份包恢复暂不可用",
        ) from exc
    except RestoreRolledBackError as exc:
        raise HTTPException(
            status_code=503,
            detail="恢复后校验失败，已安全回退到原数据库",
        ) from exc
    except RestoreUnrecoverableError as exc:
        raise HTTPException(
            status_code=503,
            detail="恢复失败且自动回退未能确认数据库可用，需要人工介入",
        ) from exc
    except RestoreSwitchError as exc:
        raise HTTPException(
            status_code=503,
            detail="数据库文件切换失败，原数据库保持不变",
        ) from exc
    return ApiResponse.ok(
        data=BackupRestoreResponse(
            backup_id=backup_id,
            operation_id=result.operation_id,
            snapshot_id=result.snapshot_id,
            source_sha256=result.source_sha256,
            backup_format=result.backup_format,
            restored_asset_count=result.restored_asset_count,
            reused_asset_count=result.reused_asset_count,
            rolled_back=result.rolled_back,
            validation=RestoreValidationResponse(
                integrity=result.validation.integrity,
                foreign_key_violations=result.validation.foreign_key_violations,
                revision=result.validation.revision,
                table_count=result.validation.table_count,
                asset_count=result.validation.asset_count,
            ),
            message="数据库已从备份还原",
        ),
        msg="还原成功",
    )


@router.delete("/{backup_id}", response_model=ApiResponse)
async def delete_backup(
    backup_id: int,
    current_user: User = Depends(get_admin_user),
):
    """删除备份记录及文件（需管理员）。

    Args:
        backup_id: 备份 ID。
    """
    await backup_service.delete(backup_id)
    return ApiResponse.ok(msg="备份已删除")
