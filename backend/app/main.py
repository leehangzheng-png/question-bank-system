"""题库管理系统 - FastAPI 应用入口。

- 结构化日志 (loguru) + Request ID 追踪
- CORS 中间件
- 速率限制 (slowapi)
- API 版本化 (/api/v1)
- 全局异常处理器
- 生命周期事件
"""

from __future__ import annotations

import asyncio
import traceback
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Query, Request, Depends
from fastapi.exceptions import RequestValidationError, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.api.images import image_response
from app.api.route_commit import CommitRoute
from app.dependencies import get_optional_user
from app.services import image_lifecycle
from loguru import logger
from slowapi.middleware import SlowAPIMiddleware
from slowapi.errors import RateLimitExceeded

from app.config import settings
from app.database import init_db, close_db, async_session_factory, get_db
from app.exceptions import AppError, NotFoundError, ConflictError
from app.limiter import limiter
from app.logging_config import setup_logging
from app.middleware.logging import RequestLoggingMiddleware, safe_route_path
from app.middleware.maintenance import MaintenanceModeMiddleware
from app.middleware.export_leases import ExportReadLeaseMiddleware
from app.middleware.upload_budget import UploadRequestBudgetMiddleware
from app.services.maintenance_service import (
    BatchImportConflict, MaintenanceConflict, MaintenanceRejected,
    maintenance_coordinator,
)
from app.services.backup_service import backup_service
from app.repositories.export_task_repo import ExportTaskRepository
from app.services.export_tasks.contracts import ExportTaskLimits
from app.services.export_tasks.files import ExportTaskFiles
from app.services.export_tasks.runtime import ExportProcessRuntime
from app.services.export_tasks.scheduler import ExportTaskScheduler
from app.services.export_tasks.service import ExportTaskService
from app.services.export_tasks.restore_guard import ExportRestoreGuard
from app.services.sqlite_restore import resolve_alembic_head
from app.services.startup_security import (
    ensure_initial_admin,
    validate_startup_security,
)
from app.api.subjects import router as subjects_router
from app.api.tags import router as tags_router
from app.api.questions import router as questions_router
from app.api.stats import router as stats_router
from app.api.images import router as images_router
from app.api.imports import (
    router as imports_router, _evict_expired_doc_sessions, _evict_durable_doc_sessions,
)
from app.api.backups import router as backups_router
from app.api.exports import router as exports_router
from app.api.export_tasks import router as export_tasks_router
from app.api.analyze import router as analyze_router
from app.api.share import router as share_router
from app.api.papers import router as papers_router
from app.api.exchange import router as exchange_router
from app.api.semantic_search import router as semantic_search_router
from app.api.solve import router as solve_router
from app.api.auth import router as auth_router
from app.api.practice import router as practice_router
from app.api.wrong_book import router as wrong_book_router
from app.api.favorites import router as favorites_router
from app.api.folder_share import router as folder_share_router
from app.api.formula_audit import router as formula_audit_router


# ============================================================
# 生命周期
# ============================================================

async def _cleanup_smart_doc_sessions() -> bool:
    try:
        async with maintenance_coordinator.background_scope('smart-doc-cleanup'):
            await _evict_expired_doc_sessions()
            await _evict_durable_doc_sessions()
        return True
    except MaintenanceRejected:
        return False


async def _smart_doc_session_cleanup_loop() -> None:
    """定时回收未确认的文档导入临时图片，不依赖后续用户请求。"""
    while True:
        await asyncio.sleep(60)
        try:
            await _cleanup_smart_doc_sessions()
            async with maintenance_coordinator.background_scope("image-assets-cleanup"):
                await image_lifecycle.reap()
        except Exception as exc:
            logger.warning("清理过期文档导入会话失败: {}", exc)


async def _shutdown_services(scheduler, cleanup_task):
    """An unconfirmed PDF exit must not skip independent resource cleanup."""
    from app.services.pdf_process.service import shutdown_pdf_workers
    try:
        await shutdown_pdf_workers()
    finally:
        try:
            if cleanup_task is not None:
                cleanup_task.cancel()
                with suppress(asyncio.CancelledError):
                    await cleanup_task
        finally:
            try:
                await scheduler.shutdown()
            finally:
                try:
                    await _cleanup_smart_doc_sessions()
                finally:
                    await close_db()

@asynccontextmanager
async def _application_lifespan(app: FastAPI):
    """应用启动/关闭时的初始化与清理。"""
    setup_logging()
    validate_startup_security(settings)
    from app.services.runtime_paths import runtime_path_report
    import json
    path_report = await asyncio.to_thread(runtime_path_report, settings)
    logger.info('Runtime paths: {}', json.dumps(path_report, ensure_ascii=False))
    settings.upload_dir_path
    settings.backup_dir_path
    settings.template_dir_path
    await init_db()
    await ensure_initial_admin(async_session_factory, settings)
    await backup_service.reconcile()
    limits = ExportTaskLimits.from_settings(settings)
    files = ExportTaskFiles(settings.export_task_dir_path, limits)
    runtime = ExportProcessRuntime(files.root, limits)
    repository = ExportTaskRepository(async_session_factory, limits)
    scheduler = ExportTaskScheduler(repository, files, runtime, maintenance_coordinator, limits)
    backup_service.export_restore_guard = ExportRestoreGuard(files, repository)
    app.state.export_scheduler = scheduler
    app.state.export_task_service = ExportTaskService(repository, async_session_factory, files,
                                                    maintenance_coordinator, limits)
    cleanup_task = None
    try:
        await scheduler.start()
        from app.services.pdf_process.service import startup_pdf_workers
        await startup_pdf_workers()
        await _cleanup_smart_doc_sessions()
        cleanup_task = asyncio.create_task(_smart_doc_session_cleanup_loop())
        yield
    finally:
        await _shutdown_services(scheduler, cleanup_task)
        logger.info("应用已关闭")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Drain password work even if startup or another resource's cleanup fails."""
    from app.services.password_work import shutdown_password_workers
    try:
        async with _application_lifespan(app):
            yield
    finally:
        await shutdown_password_workers()


# ============================================================
# 创建应用实例
# ============================================================

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="题库管理系统 API — 支持 5 种题型、科目树、标签、导入导出、统计分析",
    lifespan=lifespan,
    openapi_tags=[
        {"name": "系统", "description": "健康检查与系统信息"},
        {"name": "认证", "description": "用户登录与 Token 管理"},
        {"name": "科目管理", "description": "科目树 CRUD 与拖拽排序"},
        {"name": "标签管理", "description": "标签 CRUD，题目关联"},
        {"name": "题目管理", "description": "题目 CRUD、分页搜索、筛选、批量删除"},
        {"name": "统计面板", "description": "题型/科目/标签维度统计分析"},
        {"name": "图片管理", "description": "题目图片上传与占位符替换"},
        {"name": "导入管理", "description": "批量导入题目（CSV/Excel/JSON/Word）"},
        {"name": "导出管理", "description": "导出题目（CSV/Excel/JSON/Word/PDF）"},
        {"name": "备份管理", "description": "数据库备份与恢复"},
    ],
)

# 提交要发生在响应发出之前（见 app/api/route_commit.py）。
# FastAPI 的构造函数没有 route_class 参数，改由路由对象决定：
# 应用级路由用 app.router.route_class，子路由在 include 前统一替换。
app.router.route_class = CommitRoute

app.state.limiter = limiter

# ------------------------------------------------------------
# 中间件（按添加顺序执行：后添加的先处理请求）
# ------------------------------------------------------------
# Place the receive counter next to routing/multipart parsing.
app.add_middleware(UploadRequestBudgetMiddleware, receive_only=True)

# 2. 速率限制
app.add_middleware(SlowAPIMiddleware)

# 3. 维护闸门（请求日志随后注册并先执行，以便闸门读取 request_id）
app.add_middleware(MaintenanceModeMiddleware)

# 4. 请求日志
app.add_middleware(RequestLoggingMiddleware)

# Body budget precedes BaseHTTPMiddleware disconnect listeners.
app.add_middleware(UploadRequestBudgetMiddleware)

# CORS wraps even early upload rejections.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)

# FileResponse may finish inside BaseHTTPMiddleware before outer network send.
app.add_middleware(ExportReadLeaseMiddleware)


# ------------------------------------------------------------
# 速率限制异常处理
# ------------------------------------------------------------

@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """速率限制超限返回 429。"""
    logger.warning("速率限制触发: {path}", path=safe_route_path(request))
    return JSONResponse(
        status_code=429,
        content={"code": 429, "msg": "请求过于频繁，请稍后再试", "data": None},
    )


# ------------------------------------------------------------
# 全局异常处理器
# ------------------------------------------------------------

def _call_chain(exc: BaseException, limit: int = 6) -> str:
    """异常发生的调用链，只留「文件名:行号:函数名」。

    刻意不带源码行、不带 locals、不带异常消息：日志里出现过一次真实值就等于泄露
    （share token / 题干片段都从异常消息里流过）。要连消息一起看，只在 DEBUG 下追加，
    与响应体回显的范围保持一致。
    """
    frames = traceback.extract_tb(exc.__traceback__)[-limit:]
    if not frames:
        return '<none>'
    return ' <- '.join(f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}'
                       for frame in frames)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.error(
        "未处理异常: {method} {path} ({error_type}) 调用链: {chain}{detail}",
        method=request.method,
        path=safe_route_path(request),
        error_type=type(exc).__name__,
        chain=_call_chain(exc),
        detail=f" 详情: {str(exc)[:500]}" if settings.DEBUG else "",
    )
    # ServerErrorMiddleware renders this response outside the usual CORS/logging
    # middleware, so preserve its correlation ID and allowed-origin headers here.
    request_id = getattr(request.state, "request_id", None) or str(uuid4())
    headers = {"X-Request-ID": request_id}
    origin = request.headers.get("origin")
    if origin and (origin in settings.CORS_ORIGINS or "*" in settings.CORS_ORIGINS):
        headers.update({"Access-Control-Allow-Origin": origin,
                        "Access-Control-Allow-Credentials": "true",
                        "Access-Control-Expose-Headers": "X-Request-ID", "Vary": "Origin"})
    return JSONResponse(
        status_code=500,
        headers=headers,
        content={
            "code": 500,
            "msg": f"服务器内部错误: {str(exc)}" if settings.DEBUG else "服务器内部错误",
            "data": None,
            "request_id": request_id,
        },
    )


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    """处理自定义应用异常（NotFound/Conflict/BadRequest 等）。"""
    logger.warning(
        "{exc_name}: {method} {path}",
        exc_name=type(exc).__name__,
        method=request.method,
        path=safe_route_path(request),
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.status_code, "msg": exc.detail, "data": getattr(exc, "public_data", None)},
    )


@app.exception_handler(MaintenanceConflict)
async def maintenance_conflict_handler(request: Request, exc: MaintenanceConflict) -> JSONResponse:
    """A manual database operation cannot start while a batch import is running."""
    logger.warning(
        "MaintenanceConflict: {method} {path}",
        method=request.method,
        path=safe_route_path(request),
    )
    message = ("批量导入进行中，请结束后再执行备份或恢复"
               if isinstance(exc, BatchImportConflict)
               else "已有数据库操作正在执行")
    return JSONResponse(
        status_code=409,
        content={
            "code": "database_operation_in_progress",
            "msg": message,
            "data": None,
        },
    )


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    """处理遗留 ValueError（逐步替换为 AppError）。"""
    logger.warning(
        "ValueError: {method} {path}",
        method=request.method,
        path=safe_route_path(request),
    )
    return JSONResponse(
        status_code=400,
        content={"code": 400, "msg": str(exc), "data": None},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    request: Request, exc: RequestValidationError,
) -> JSONResponse:
    errors: list[str] = []
    for error in exc.errors():
        loc = " → ".join(str(p) for p in error["loc"])
        errors.append(f"{loc}: {error['msg']}")
    detail = "参数校验失败: " + "; ".join(errors)

    logger.warning(
        "参数校验失败: {method} {path}",
        method=request.method,
        path=safe_route_path(request),
    )
    return JSONResponse(
        status_code=422,
        content={"code": 422, "msg": detail, "data": None},
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(
    request: Request, exc: HTTPException,
) -> JSONResponse:
    logger.info(
        "HTTP {status}: {method} {path}",
        status=exc.status_code,
        method=request.method,
        path=safe_route_path(request),
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": exc.status_code,
            "msg": exc.detail if isinstance(exc.detail, str) else str(exc.detail),
            "data": None,
        },
    )


# ------------------------------------------------------------
# 注册路由 — /api/v1（主要） + /api（向后兼容）
# ------------------------------------------------------------

ROUTE_REGISTRY: list[tuple] = [
    (exchange_router, "/api/exchange", "题库交换"),
    (subjects_router, "/api/subjects", "科目管理"),
    (tags_router, "/api/tags", "标签管理"),
    (questions_router, "/api/questions", "题目管理"),
    (stats_router, "/api/stats", "统计面板"),
    (images_router, "/api/images", "图片管理"),
    (imports_router, "/api/imports", "导入管理"),
    (backups_router, "/api/backups", "备份管理"),
    (export_tasks_router, "/api/exports/tasks", "导出任务"),
    (exports_router, "/api/exports", "导出管理"),
    (share_router, "/api/share", "题目分享"),
    (analyze_router, "/api/analyze", "AI分析"),
    (papers_router, "/api/papers", "试卷管理"),
    (auth_router, "/api/auth", "认证"),
    (solve_router, "/api/solve", "AI解题"),
    (semantic_search_router, "/api/semantic-search", "AI语义搜索"),
    (practice_router, "/api/practice", "练习模式"),
    (wrong_book_router, "/api/wrong-book", "错题本"),
    (favorites_router, "/api/favorites", "收藏夹"),
    (folder_share_router, "/api/share/folder", "收藏夹分享"),
    (formula_audit_router, "/api/formula-audit", "公式体检"),
]

for router, path, tag in ROUTE_REGISTRY:
    # 版本化路径（主要）
    v1_path = path.replace("/api/", "/api/v1/")
    app.include_router(router, prefix=v1_path, tags=[tag])
    # 旧路径（向后兼容，不显示在 OpenAPI schema）
    app.include_router(router, prefix=path, include_in_schema=False)

# 静态文件
@app.get("/uploads/{reference:path}", include_in_schema=False)
async def protected_upload(reference: str, thumb: int | None = Query(default=None, ge=32, le=1024),
                           db=Depends(get_db), user=Depends(get_optional_user)):
    """图片原图；带 `?thumb=<边长>` 时返回缓存缩略图（WebP）。"""
    return await image_response(reference, db, user, thumb)


# ------------------------------------------------------------
# 健康检查（无版本号）
# ------------------------------------------------------------

@app.get("/api/health", tags=["系统"])
async def health_check():
    """健康检查接口 — 含数据库连接探测。"""
    scheduler = getattr(app.state, 'export_scheduler', None)
    if scheduler is not None and not scheduler.is_ready:
        return JSONResponse(status_code=503, content={
            'code': 503, 'msg': '导出调度暂不可用', 'data': {
                'version': settings.APP_VERSION, 'database': 'not_ready',
                'status': 'unavailable', 'export_tasks': 'unavailable'}})
    if maintenance_coordinator.is_maintenance:
        readiness = (
            "unavailable" if maintenance_coordinator.is_unavailable else "maintenance"
        )
        return JSONResponse(
            status_code=503,
            content={
                "code": 503,
                "msg": "服务暂不可用",
                "data": {
                    "version": settings.APP_VERSION,
                    "database": "not_ready",
                    "status": readiness,
                },
            },
        )

    db_status = "ok"
    try:
        from app.database import engine
        from app.services.schema_readiness import require_database_schema

        async with engine.connect() as conn:
            expected_revision = await asyncio.to_thread(
                resolve_alembic_head,
                Path(__file__).resolve().parent.parent / "alembic.ini",
                settings.database_url,
            )
            await conn.run_sync(require_database_schema, expected_revision)
    except Exception as exc:
        db_status = "error"
        logger.error("健康检查数据库连接失败: {}", exc)

    status_code = 0 if db_status == "ok" else 1
    content = {
        "code": status_code,
        "msg": "服务正常运行" if status_code == 0 else "服务异常",
        "data": {
            "version": settings.APP_VERSION,
            "database": db_status,
            "status": "ready" if status_code == 0 else "unavailable",
        },
    }
    if status_code != 0:
        return JSONResponse(status_code=503, content=content)
    return content


@app.get("/api/v1/health", tags=["系统"], include_in_schema=False)
async def health_check_v1():
    """健康检查 /api/v1 别名。"""
    return await health_check()
