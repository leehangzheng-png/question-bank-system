"""试卷管理 API — CRUD、题目管理、导出。"""
from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Query, Path
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.dependencies import get_current_user
from app.exceptions import NotFoundError, BadRequestError, PayloadTooLargeError, ValidationError
from app.services.exporters.render_error import ExportRenderError
from app.models.paper import Paper
from app.models.user import User
from app.repositories.paper_repo import PaperRepo
from app.schemas.common import ApiResponse, PaginatedData
from app.services.paper_service import paper_service
from app.api.route_commit import CommitRoute
from app.schemas.paper_schema import (
    PaperPreviewRequest,
    PaperCreate,
    PaperUpdate,
    PaperResponse,
    PaperDetailResponse,
    AddQuestionsRequest,
    ReorderQuestionsRequest,
    RemoveQuestionsRequest,
    PaperExportRequest,
)

router = APIRouter(route_class=CommitRoute)
paper_repo = PaperRepo()


async def _get_owned_paper(
    db: AsyncSession, paper_id: int, current_user: User,
) -> Paper:
    """获取当前用户拥有的试卷；不暴露其他用户试卷是否存在。"""
    paper = await paper_repo.get_by_id_for_user(db, paper_id, current_user.id)
    if not paper:
        raise NotFoundError(f"试卷 {paper_id} 不存在")
    return paper


# ------------------------------------------------------------
# 试卷 CRUD
# ------------------------------------------------------------

@router.get("/", response_model=ApiResponse[PaginatedData[PaperResponse]])
async def list_papers(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """列出当前用户的试卷（分页）。"""
    papers, total = await paper_repo.list_by_user(
        db, user_id=current_user.id, page=page, page_size=page_size,
    )
    return ApiResponse.ok(data=PaginatedData(
        items=[PaperResponse.model_validate(p) for p in papers],
        total=total,
        page=page,
        page_size=page_size,
    ))


@router.post("/", response_model=ApiResponse[PaperResponse])
async def create_paper(
    body: PaperCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """创建新试卷。"""
    paper = await paper_service.create(db, current_user.id, body)
    return ApiResponse.ok(data=PaperResponse.model_validate(paper), msg="试卷已创建")


@router.get("/{paper_id}", response_model=ApiResponse[PaperDetailResponse])
async def get_paper(
    paper_id: int = Path(gt=0, le=9223372036854775807),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """获取试卷详情（含完整题目数据）。"""
    paper = await _get_owned_paper(db, paper_id, current_user)

    questions = await paper_repo.load_questions_for_paper(db, paper)
    detail = PaperDetailResponse(
        id=paper.id, title=paper.title, description=paper.description, version=paper.version,
        question_count=paper.question_count, total_score=paper.total_score,
        time_limit_minutes=paper.time_limit_minutes,
        created_at=paper.created_at, updated_at=paper.updated_at,
        questions=questions,
    )
    return ApiResponse.ok(data=detail)


@router.put("/{paper_id}", response_model=ApiResponse[PaperResponse])
async def update_paper(
    body: PaperUpdate,
    paper_id: int = Path(gt=0, le=9223372036854775807),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """原子更新试卷元信息及完整题单，version冲突返回409。"""
    changes = body.model_dump(exclude_unset=True, exclude={'version'})
    paper = await paper_service.mutate(db, paper_id, current_user.id, body.version, changes)
    return ApiResponse.ok(data=PaperResponse.model_validate(paper), msg="已更新")


@router.delete("/{paper_id}", response_model=ApiResponse[None])
async def delete_paper(
    paper_id: int = Path(gt=0, le=9223372036854775807),
    version: int | None = Query(default=None, ge=1, le=9223372036854775807),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """删除试卷。"""
    await paper_service.delete(db, paper_id, current_user.id, version)
    return ApiResponse.ok(msg="已删除")


# ------------------------------------------------------------
# 题目管理
# ------------------------------------------------------------

@router.post("/{paper_id}/add-questions", response_model=ApiResponse[PaperResponse])
async def add_questions_to_paper(
    body: AddQuestionsRequest,
    paper_id: int = Path(gt=0, le=9223372036854775807),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """向试卷追加题目。"""
    paper = await paper_service.mutate(db, paper_id, current_user.id, body.version,
        body.model_dump(exclude={'version'}), operation='add')
    return ApiResponse.ok(data=PaperResponse.model_validate(paper), msg=f"已添加 {len(body.items)} 道题")


@router.post("/{paper_id}/remove-questions", response_model=ApiResponse[PaperResponse])
async def remove_questions_from_paper(
    body: RemoveQuestionsRequest,
    paper_id: int = Path(gt=0, le=9223372036854775807),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """从试卷移除题目。"""
    paper = await paper_service.mutate(db, paper_id, current_user.id, body.version,
        body.model_dump(exclude={'version'}), operation='remove')
    return ApiResponse.ok(data=PaperResponse.model_validate(paper), msg=f"已移除 {len(body.qids)} 道题")


@router.post("/{paper_id}/reorder", response_model=ApiResponse[PaperResponse])
async def reorder_paper_questions(
    body: ReorderQuestionsRequest,
    paper_id: int = Path(gt=0, le=9223372036854775807),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """重排试卷题目顺序和配分。"""
    paper = await paper_service.mutate(db, paper_id, current_user.id, body.version,
        body.model_dump(exclude={'version'}), operation='reorder')
    return ApiResponse.ok(data=PaperResponse.model_validate(paper), msg="题目顺序已更新")


# ------------------------------------------------------------
# 试卷导出
# ------------------------------------------------------------

@router.post("/preview-pages", response_model=ApiResponse[dict])
async def preview_paper_pages(
    body: PaperPreviewRequest,
    current_user: User = Depends(get_current_user),
):
    """按当前编辑内容渲染 A4 预览页（PNG），与导出走同一套排版。

    组卷中栏的分页此前是前端按块高估算的，和 PDF 的实际流量总有偏差，
    页尾会出现「看着还有地方却没放题目」的空白。这里直接用导出器排版并
    逐页栅格化，保证屏幕上看到的分页就是导出的分页。
    """
    import base64

    import fitz  # PyMuPDF

    from app.services.exporters.paper_pdf_exporter import PaperPdfExporter

    questions = [question.model_dump() for question in body.questions]
    paper = SimpleNamespace(
        title=body.title, total_score=body.total_score,
        time_limit_minutes=body.time_limit_minutes,
    )
    exporter = PaperPdfExporter()
    try:
        # 预览用宽松模式：个别公式/图片坏了先退回可读文本，别让整页预览 500。
        # 正式导出（/{paper_id}/export）仍是严格模式，坏公式会得到明确的 422/413。
        buf = await asyncio.to_thread(
            exporter.export, paper, questions,
            include_answers=False, watermark=False, username=current_user.username,
            image_scale=body.image_scale, strict=False,
        )
    except ExportRenderError as exc:
        error = PayloadTooLargeError if exc.code == 'formula_budget' else ValidationError
        raise error(exc.detail) from exc
    document = fitz.open(stream=buf.getvalue(), filetype="pdf")
    try:
        if document.page_count > 30:
            raise ValidationError("试卷页数超过 30 页，请先拆分后再预览")
        zoom = 1.2
        pages = []
        for page in document:
            pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
            pages.append(base64.b64encode(pixmap.tobytes("png")).decode("ascii"))
        width = document[0].rect.width * zoom
        height = document[0].rect.height * zoom
    finally:
        document.close()
    return ApiResponse.ok(data={
        "page_count": len(pages), "width": round(width, 1), "height": round(height, 1),
        "pages": pages,
    })


CONTENT_TYPE_MAP = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
EXT_MAP = {"pdf": ".pdf", "docx": ".docx"}


@router.post("/{paper_id}/export", response_class=StreamingResponse)
async def export_paper(
    body: PaperExportRequest, paper_id: int = Path(gt=0, le=9223372036854775807),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """导出试卷为 PDF 或 Word 格式。"""
    from app.services.image_lifecycle import fence, complete_thread
    await fence(db)
    paper = await paper_repo.get_by_id_for_user(db, paper_id, current_user.id, current_read=True)
    if paper is None:
        raise NotFoundError(f"试卷 {paper_id} 不存在")

    if body.format not in ("pdf", "docx"):
        raise BadRequestError(f"不支持的导出格式: {body.format}")

    questions = await paper_repo.load_questions_for_paper(db, paper, current_read=True)
    # Exporters read source image files. Keep the fence until the rendering
    # thread finishes, including cancellation, so reaping cannot remove them.

    try:
        if body.format == "pdf":
            from app.services.exporters.paper_pdf_exporter import PaperPdfExporter
            exporter = PaperPdfExporter()
            buf = await complete_thread(exporter.export,
                paper, questions,
                include_answers=body.include_answers,
                watermark=body.watermark,
                username=current_user.username,
                image_scale=body.image_scale,
            )
        else:
            from app.services.exporters.paper_word_exporter import PaperWordExporter
            exporter = PaperWordExporter()
            buf = await complete_thread(
                exporter.export, paper, questions, include_answers=body.include_answers,
                image_scale=body.image_scale,
            )
    except ExportRenderError as exc:
        error = PayloadTooLargeError if exc.code == 'formula_budget' else ValidationError
        raise error(exc.detail) from exc

    await db.commit()
    filename = f"paper_{paper_id}{EXT_MAP[body.format]}"
    return StreamingResponse(
        io.BytesIO(buf.getvalue()),
        media_type=CONTENT_TYPE_MAP[body.format],
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )