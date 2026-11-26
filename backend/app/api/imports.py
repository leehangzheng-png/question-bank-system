"""导入管理 API — 预览、确认、历史、AI 智能识别。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4, uuid5, NAMESPACE_URL

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, Field, model_validator, TypeAdapter, ValidationError

from loguru import logger

from app.api.upload_route import SafeUploadRoute
from app.config import settings
from app.schemas.common import ApiResponse
from app.schemas.import_schema import (
    ImportPreviewResponse,
    ImportResultResponse,
    ImportHistoryItem,
    QuickImportQuestion,
    QuickImportRequest,
    ImportTargets, FileImportSelection, PositiveId,
)
from app.services.import_service import import_service
from app.services.import_audit import source_filename as clean_source_filename, audit_fields, snapshot_digest, record_result
from app.services.smart_parse_service import smart_parse_service
from app.services.smart_doc_parser import smart_doc_parser
from app.services.preview_defects import (
    blocked_indices, question_defects, reason as defect_reason,
)
from app.services.upload_format import validate_import_upload, validate_smart_doc_upload
from app.services.upload_budget import read_upload_limited
from app.services.image_lifecycle import complete_thread
from app.services.export_tasks.async_cleanup import settle
from app.services.pdf_process.service import parse_pdf_document
from app.services.question_image_fields import map_answer_text
from app.services.answer_format import has_known_answer
from app.services.import_commit import (
    build_import_question, require_known_import_answer, resolve_import_targets,
)
from app.dependencies import get_admin_user, get_current_user
from app.services.maintenance_service import maintenance_coordinator
from app.models.user import User
from app.models.smart_doc_session import SmartDocSession
from app.models.smart_text_draft import SmartTextDraft
from app.exceptions import BadRequestError, NotFoundError

router = APIRouter(route_class=SafeUploadRoute)


# ------------------------------------------------------------
# AI 智能解析 Schema
# ------------------------------------------------------------

class SmartParseRequest(BaseModel):
    """智能解析请求。"""
    text: str = Field(..., min_length=10, description="待解析的题目文本")


class SmartParseItem(BaseModel):
    """单道智能解析题目。"""
    index: int
    type: int
    type_name: str
    difficulty: int
    content: str
    content_full: str
    options: list[str] | None = None
    answer: object
    explanation: str | None = None
    token: str
    uncertain: bool = False
    image_urls: list[str] = Field(default_factory=list)
    session_id: str = ""
    model_config = {"extra": "allow"}


class SmartParseResponse(BaseModel):
    """智能解析响应。"""
    total_count: int
    questions: list[SmartParseItem]
    session_id: str = ""
    image_urls: list[str] = Field(default_factory=list)
    image_count: int = 0
    expected_count: int = 0
    warning: str = ""
    mode: str = ""
    extraction: dict = Field(default_factory=dict)
    unassigned_image_urls: list[str] = Field(default_factory=list)
    blocked_indices: list[int] = Field(default_factory=list)
    draft_id: str = ""
    version: int = 0
    review_available: bool = False


class SmartConfirmRequest(ImportTargets):
    """只确认已持久化的预览，提交选中题目的编辑值。"""
    draft_id: str = Field(..., min_length=32, max_length=32)
    version: int = Field(..., strict=True, ge=1)
    questions: list[QuickImportQuestion] = Field(..., min_length=1, max_length=100)

    model_config = {"extra": "forbid"}


@router.post("/preview", response_model=ApiResponse[ImportPreviewResponse])
async def preview_import(
    file: UploadFile = File(...),
    format: str = "auto",
    csv_encoding: str = Query(default="auto"),
    csv_delimiter: str = Query(default="auto"),
    subject_id: Annotated[int | None, Query(gt=0)] = None,
    dedup_scope: Annotated[Literal['global', 'subject'], Query()] = 'global',
    duplicate_policy: Annotated[Literal['skip', 'keep'], Query()] = 'skip',
    current_user: User = Depends(get_admin_user),
):
    """解析上传文件并返回预览数据。

    Args:
        file: 上传的导入文件。
        format: 文件格式 (csv/xlsx/json/docx)。

    Returns:
        预览数据（含唯一 token、去重标记）。
    """
    if not file.filename:
        raise BadRequestError("未选择文件")

    content = await read_upload_limited(file, import_service.MAX_FILE_SIZE)
    format = validate_import_upload(file.filename, content, format)
    ext = Path(file.filename).suffix.lower()
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        tmp.write(content)

    try:
        dedup_options = {}
        if subject_id is not None: dedup_options['subject_id'] = subject_id
        if dedup_scope != 'global': dedup_options['dedup_scope'] = dedup_scope
        if duplicate_policy != 'skip': dedup_options['duplicate_policy'] = duplicate_policy
        preview_data = await import_service.preview(
            tmp_path, format, csv_encoding=csv_encoding, csv_delimiter=csv_delimiter,
            **dedup_options,
        )
        preview_data["filename"] = clean_source_filename(file.filename)
        return ApiResponse.ok(data=ImportPreviewResponse(**preview_data))

    finally:
        if tmp_path.exists():
            tmp_path.unlink()


@router.post("/confirm", response_model=ApiResponse[ImportResultResponse])
async def confirm_import(
    file: UploadFile = File(...),
    selected_tokens: str = Form(..., description="选中的 token 列表 (JSON 数组字符串)"),
    subject_id: str = Form(default="", description="覆盖科目 ID"),
    tag_ids: str = Form(default="[]", description="附加标签 ID 列表 (JSON 数组字符串)"),
    format: str = Form(default="auto", description="文件格式"),
    source_fingerprint: str = Form(..., min_length=64, max_length=64, pattern="^[0-9a-f]{64}$"),
    csv_encoding: str = Form(default="auto", description="CSV 编码：auto/utf-8-sig/utf-8/gbk/gb18030"),
    csv_delimiter: str = Form(default="auto", description="CSV 分隔符：auto/逗号/制表符/分号/竖线"),
    edited_questions: Annotated[str | None, Form(description="复核后的选中题目 JSON 数组")] = None,
    dedup_scope: Annotated[str, Form()] = 'global',
    duplicate_policy: Annotated[str, Form()] = 'skip',
    current_user: User = Depends(get_admin_user),
):
    """确认导入选中的题目。

    需上传与预览时相同的文件，并通过 Form 传递确认参数。

    Args:
        file: 导入文件（与预览时相同）。
        selected_tokens: 选中的 token JSON 数组字符串，如 '["abc","def"]'。
        subject_id: 覆盖的科目 ID（空字符串表示不覆盖）。
        tag_ids: 附加标签 ID JSON 数组字符串，如 '[1,2]'。
        format: 文件格式。

    Returns:
        导入结果统计。
    """
    if not file.filename:
        raise BadRequestError("未选择文件")

    try:
        selection = FileImportSelection(
            selected_tokens=json.loads(selected_tokens),
            tag_ids=json.loads(tag_ids),
            subject_id=int(subject_id) if re.fullmatch(r"[1-9][0-9]*", subject_id) else None,
            dedup_scope=dedup_scope, duplicate_policy=duplicate_policy,
        )
        if subject_id and not re.fullmatch(r"[1-9][0-9]*", subject_id):
            raise ValueError("subject_id 必须为正整数")
    except (ValueError, TypeError) as exc:
        raise BadRequestError("导入参数无效：科目须为正整数，token/标签须为无重复的正确类型数组") from exc
    tokens, parsed_tag_ids, parsed_subject_id = selection.selected_tokens, selection.tag_ids, selection.subject_id

    edits = None
    if edited_questions is not None:
        try:
            edits = TypeAdapter(list[QuickImportQuestion]).validate_json(edited_questions)
        except ValidationError as exc:
            raise BadRequestError("复核题目格式错误，请检查题型、难度和完整字段") from exc
    content = await read_upload_limited(file, import_service.MAX_FILE_SIZE)
    format = validate_import_upload(file.filename, content, format)
    ext = Path(file.filename).suffix.lower()
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        tmp.write(content)

    try:
        result = await import_service.confirm(
            file_path=tmp_path,
            format=format,
            selected_tokens=tokens,
            subject_id=parsed_subject_id,
            dedup_scope=selection.dedup_scope, duplicate_policy=selection.duplicate_policy,
            tag_ids=parsed_tag_ids,
            csv_encoding=csv_encoding,
            csv_delimiter=csv_delimiter,
            expected_source_fingerprint=source_fingerprint,
            original_filename=clean_source_filename(file.filename), owner_id=getattr(current_user, "id", None),
            **({"edited_questions": edits} if edits is not None else {}),
        )
        return ApiResponse.ok(data=ImportResultResponse(**result), msg="导入完成")

    finally:
        if tmp_path.exists():
            tmp_path.unlink()


@router.get("/history", response_model=ApiResponse[list[ImportHistoryItem]])
async def get_import_history(current_user: User = Depends(get_admin_user)):
    """获取导入历史记录（最近50条）。"""
    records = await import_service.get_history()
    return ApiResponse.ok(data=[
        ImportHistoryItem.model_validate(r) for r in records
    ])


@router.get("/history/{import_id}", response_model=ApiResponse[ImportHistoryItem])
async def get_import_detail(import_id: int, current_user: User = Depends(get_admin_user)):
    """获取单条导入记录详情。"""
    record = await import_service.get_history_by_id(import_id)
    if record is None:
        raise NotFoundError(f"导入记录不存在: id={import_id}")
    return ApiResponse.ok(data=ImportHistoryItem.model_validate(record))


# ------------------------------------------------------------
# AI 智能解析端点
# ------------------------------------------------------------

@router.post("/smart-parse", response_model=ApiResponse[SmartParseResponse])
async def smart_parse(body: SmartParseRequest, current_user: User = Depends(get_admin_user)):
    """AI 智能解析：将任意文本解析为结构化题目。

    只需粘贴题目文本（支持任意格式），AI 自动识别题型/选项/答案。

    需要配置 AI_API_KEY 环境变量。
    """
    result = await smart_parse_service.parse(body.text)
    questions = [SmartParseItem(**{**q, "token": uuid4().hex}) for q in result["questions"]]
    draft_id = uuid4().hex
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    from app.database import async_session_factory
    async with async_session_factory() as session:
        session.add(SmartTextDraft(
            id=draft_id,
            user_id=current_user.id,
            version=1,
            status="ready",
            questions=[question.model_dump(mode="json") for question in questions],
            source_digest=hashlib.sha256(body.text.encode("utf-8")).hexdigest(),
            created_at=now,
            expires_at=now + timedelta(minutes=30),
        ))
        await session.commit()
    return ApiResponse.ok(
        data=SmartParseResponse(
            total_count=result["total_count"],
            questions=questions,
            expected_count=result.get("expected_count", 0),
            warning=result.get("warning", ""),
            mode=result.get("mode", ""),
            draft_id=draft_id,
            version=1,
        )
    )


@router.post("/smart-parse/confirm", response_model=ApiResponse[ImportResultResponse])
async def smart_parse_confirm(body: SmartConfirmRequest, current_user: User = Depends(get_admin_user)):
    """将用户编辑的选中题目导入；不对原文再次运行 AI。"""
    from sqlalchemy import and_, or_, select, update
    from app.database import async_session_factory
    from app.models.import_record import ImportRecord
    from app.services.backup_service import backup_service

    digest = hashlib.sha256(json.dumps(
        body.model_dump(mode="json"), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with async_session_factory() as lookup_db:
        draft = await lookup_db.get(SmartTextDraft, body.draft_id)
        if draft is None or draft.user_id != current_user.id:
            raise NotFoundError("文本导入草稿不存在")
        if draft.version != body.version:
            raise BadRequestError("草稿版本不匹配，请重新预览")
        prior_record = (await lookup_db.execute(select(ImportRecord).where(
            ImportRecord.smart_text_draft_id == body.draft_id,
        ))).scalar_one_or_none()
        if prior_record is not None:
            if draft.confirmation_digest != digest:
                raise BadRequestError("草稿已使用不同内容确认")
            return _smart_text_record_response(prior_record)
        if draft.expires_at <= now:
            raise BadRequestError("草稿已过期，请重新解析")
        if draft.status == "confirming":
            if draft.confirmation_digest != digest:
                raise BadRequestError("草稿已使用不同内容确认")
            if draft.lease_until is None or draft.lease_until > now:
                raise BadRequestError("草稿正在确认，请稍后重试")
        elif draft.status != "ready":
            raise BadRequestError("草稿状态无效，请重新解析")
        snapshot_tokens = {q["token"] for q in draft.questions}
        target_subject_id, _ = await resolve_import_targets(lookup_db, body.subject_id, body.tag_ids)
        for q in body.questions:
            build_import_question(question_type=q.type, subject_id=target_subject_id,
                difficulty=q.difficulty, content=q.content_full, options=q.options,
                answer=q.answer, explanation=q.explanation, tags=[])

    tokens = [q.token for q in body.questions]
    if len(set(tokens)) != len(tokens) or any(token not in snapshot_tokens for token in tokens):
        raise BadRequestError("选中题目标识无效")
    if any(not q.content_full.strip() for q in body.questions):
        raise BadRequestError("题干不能为空")
    snapshot_by_token = {q["token"]: q for q in draft.questions}
    for q in body.questions:
        require_known_import_answer(q.answer, q.type)
        if snapshot_by_token[q.token].get("uncertain") and not q.answer_reviewed:
            raise BadRequestError("不确定答案必须先人工核验，再确认导入")

    claim_id = uuid4().hex
    claim_now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with async_session_factory() as claim_db:
        claimed = await claim_db.execute(update(SmartTextDraft).where(
                SmartTextDraft.id == body.draft_id,
                SmartTextDraft.user_id == current_user.id,
                SmartTextDraft.version == body.version,
                SmartTextDraft.expires_at > claim_now,
                or_(
                    SmartTextDraft.status == "ready",
                    and_(SmartTextDraft.status == "confirming",
                         SmartTextDraft.lease_until <= claim_now,
                         SmartTextDraft.confirmation_digest == digest),
                ),
            ).values(
                status="confirming", claim_id=claim_id,
                lease_until=claim_now + timedelta(minutes=10),
                confirmation_digest=digest,
            ))
        await claim_db.commit()
    if claimed.rowcount != 1:
        async with async_session_factory() as retry_db:
            retry_draft = await retry_db.get(SmartTextDraft, body.draft_id)
            retry_record = (await retry_db.execute(select(ImportRecord).where(
                ImportRecord.smart_text_draft_id == body.draft_id,
            ))).scalar_one_or_none()
            if (retry_draft is not None and retry_record is not None
                    and retry_draft.confirmation_digest == digest):
                return _smart_text_record_response(retry_record)
        raise BadRequestError("草稿正在确认或已过期，请稍后重试")

    try:
        backup_record = await backup_service.create(note="AI 智能导入前备份")
        async with async_session_factory() as session:
            from app.services.image_lifecycle import fence
            await fence(session)
            target_subject_id, tags = await resolve_import_targets(
                session, body.subject_id, body.tag_ids,
            )
            completed = await session.execute(update(SmartTextDraft).where(
                SmartTextDraft.id == body.draft_id,
                SmartTextDraft.status == "confirming",
                SmartTextDraft.claim_id == claim_id,
            ).values(status="completed", claim_id=None, lease_until=None))
            if completed.rowcount != 1:
                raise BadRequestError("草稿确认租约已失效，请重新查询结果")
            for pq in body.questions:
                content = pq.content_full
                q = build_import_question(
                    question_type=pq.type,
                    subject_id=target_subject_id,
                    difficulty=pq.difficulty,
                    content=content,
                    options=pq.options,
                    answer=pq.answer,
                    explanation=pq.explanation,
                    tags=tags,
                )
                session.add(q)
            record = ImportRecord(
                filename="粘贴文本",
                format="ai",
                smart_text_draft_id=body.draft_id,
                **audit_fields(owner_id=current_user.id, source_digest=draft.source_digest or snapshot_digest(draft.questions),
                    source_kind="text" if draft.source_digest else "draft_snapshot", backup=backup_record),
                total_count=len(body.questions),
                success_count=len(body.questions),
                fail_count=0,
                backup_path=str(backup_record.path) if backup_record else None,
            )
            session.add(record)
            await session.commit()
            await session.refresh(record)
    except BaseException:
        try:
            await _release_smart_text_claim(body.draft_id, claim_id)
        except BaseException as release_exc:
            logger.warning("文本草稿失败后释放领取状态失败: {}", release_exc)
        raise

    return _smart_text_record_response(record)


async def _release_smart_text_claim(draft_id: str, claim_id: str) -> None:
    """只释放本次仍持有的领取；已提交或被新请求接管时不回退状态。"""
    from sqlalchemy import update
    from app.database import async_session_factory

    async with async_session_factory() as session:
        await session.execute(update(SmartTextDraft).where(
            SmartTextDraft.id == draft_id,
            SmartTextDraft.status == "confirming",
            SmartTextDraft.claim_id == claim_id,
        ).values(
            status="ready", claim_id=None, lease_until=None,
            confirmation_digest=None,
        ))
        await session.commit()


def _smart_text_record_response(record: ImportRecord) -> ApiResponse[ImportResultResponse]:
    return ApiResponse.ok(
        data=ImportResultResponse(
            **record_result(record),
        ),
        msg=f"AI 智能导入完成：成功 {record.success_count} 条",
    )


# ------------------------------------------------------------
# 快速导入 — 直接接受编辑后的题目数据，跳过 AI 重新解析
# ------------------------------------------------------------

@router.post("/quick-import", response_model=ApiResponse[ImportResultResponse])
async def quick_import(body: QuickImportRequest, current_user: User = Depends(get_admin_user)):
    """手工快速导入，直接接受题目数据，不依赖 AI 文本预览草稿。"""
    from app.database import async_session_factory
    from app.models.import_record import ImportRecord
    from app.services.backup_service import backup_service

    for q in body.questions:
        require_known_import_answer(q.answer, q.type)

    async with async_session_factory() as validation_db:
        target_subject_id, _ = await resolve_import_targets(validation_db, body.subject_id, body.tag_ids)
        for q in body.questions:
            build_import_question(question_type=q.type, subject_id=target_subject_id,
                difficulty=q.difficulty, content=q.content_full or q.content, options=q.options,
                answer=q.answer, explanation=q.explanation, tags=[])

    # 备份
    backup_record = await backup_service.create(note="快速导入前备份")

    async with async_session_factory() as session:
        from app.services.image_lifecycle import fence
        await fence(session)
        target_subject_id, tags = await resolve_import_targets(
            session, body.subject_id, body.tag_ids,
        )
        success = 0
        fail = 0
        import_id = 0
        try:
            for q in body.questions:
                content = q.content_full or q.content
                question = build_import_question(
                    question_type=q.type,
                    subject_id=target_subject_id,
                    difficulty=q.difficulty,
                    content=content,
                    options=q.options,
                    answer=q.answer,
                    explanation=q.explanation,
                    tags=tags,
                )
                session.add(question)
                success += 1

            # 记录
            record = ImportRecord(
                filename="手工快速录入",
                **audit_fields(owner_id=getattr(current_user, "id", None), source_digest=snapshot_digest(body.model_dump(mode="json")),
                    source_kind="manual", backup=backup_record),
                format="quick",
                total_count=len(body.questions),
                success_count=success,
                fail_count=fail,
                backup_path=str(backup_record.path) if backup_record else None,
            )
            session.add(record)
            await session.commit()
            # 在 commit 后刷新以获取自增 ID
            await session.refresh(record)
            import_id = record.id  # type: ignore[attr-defined]

        except Exception:
            await session.rollback()
            raise

    return ApiResponse.ok(
        data=ImportResultResponse(
            import_id=import_id,
            filename="手工快速录入",
            backup_id=getattr(backup_record, "id", None),
            format="quick",
            total=len(body.questions),
            success=success,
            fail=fail,
        ),
        msg=f"快速导入完成：成功 {success} 条",
    )


# ------------------------------------------------------------
# 文档智能导入（Word/PDF 含图片）— 一次上传，session 机制
# ------------------------------------------------------------

# 暂存预览结果：{session_id: {"questions": [...], "image_urls": [...],
#                            "image_count": int, "created_at": float}}
_smart_doc_sessions: dict[str, dict] = {}

# 会话有效期（秒），过期自动清理，避免内存与临时图片无限累积
_SMART_DOC_SESSION_TTL: float = 30 * 60
_SMART_DOC_IMAGE_RE = re.compile(r"\{\{img:(\d+)\}\}")


def _purge_doc_temp_images(session_id: str) -> None:
    """删除 smart_doc 会话的临时图片目录。"""
    import shutil

    temp_dir = settings.upload_dir_path / "smart_doc" / session_id
    if temp_dir.exists():
        shutil.rmtree(temp_dir, ignore_errors=True)


def _doc_temp_image_path(session_id: str, image_index: int) -> Path:
    """返回智能文档会话中某张图片的暂存路径。"""
    return settings.upload_dir_path / "smart_doc" / session_id / f"img_{image_index}.png"


async def _discard_doc_session(session_id: str) -> None:
    """从内存和磁盘同时丢弃未确认的文档导入会话。"""
    _smart_doc_sessions.pop(session_id, None)
    await complete_thread(_purge_doc_temp_images, session_id)


async def release_document_session(session_id: str, *, user_id: int | None = None) -> bool:
    """结束一个还没确认完的草稿会话，并立刻回收它的暂存图片。

    设计 §4.2 对批量的要求是「每份一会话、完成即回收」；这条是它唯一的落地出口，
    HTTP 侧的取消端点与批次执行器都走这里，避免出现第二套"会话算不算结束"的判断。

    只推进 ready→cancelled 这一条 CAS：confirming（正在提交）交给既有租约与
    `_evict_durable_doc_sessions`，completed/expired 本来就可回收，这里都不越权。
    会话行的 questions/review_state 仍留在库里，报告工具的「待补答案」照样读得到题干；
    消失的只有暂存图片，所以未入库的那些行要从原件重新预览（用户 2026-11-11 决定：
    批次用完的草稿不保留 24 小时）。
    """
    from sqlalchemy import update
    from app.database import async_session_factory

    conditions = [SmartDocSession.id == session_id, SmartDocSession.status == "ready"]
    if user_id is not None:
        conditions.append(SmartDocSession.user_id == user_id)
    async with async_session_factory() as state_db:
        changed = await state_db.execute(
            update(SmartDocSession).where(*conditions).values(status="cancelled")
        )
        await state_db.commit()
        released = changed.rowcount == 1
    if released:
        await complete_thread(_purge_doc_temp_images, session_id)
    return released


def _localize_question_image_references(
    q_data: dict,
) -> tuple[str, list[str] | None, str | None, object, list[int]]:
    """将文档级 ``{{img:N}}`` 引用改写为题目级连续索引。

    文档提取阶段的 N 是整份文档的图片序号；Question.images 却只能保存
    本题使用的图片。若不重映射，题干中的 ``{{img:3}}`` 会错误指向本题
    images 的第 4 项（通常不存在）。本函数处理题干、选项、解析和答案，并按首次
    出现顺序建立稳定映射，同一张图在同题多次出现仍复用一个本地索引。
    """
    content = q_data.get("content_full", q_data.get("content", "")) or ""
    options = q_data.get("options")
    option_texts = [str(option) for option in options] if options else []
    explanation = q_data.get("explanation")

    global_to_local: dict[int, int] = {}
    ordered_indices: list[int] = []

    def _replace(match: re.Match[str]) -> str:
        global_index = int(match.group(1))
        if global_index not in global_to_local:
            global_to_local[global_index] = len(ordered_indices)
            ordered_indices.append(global_index)
        return f"{{{{img:{global_to_local[global_index]}}}}}"

    localized_content = _SMART_DOC_IMAGE_RE.sub(_replace, content)
    localized_options = [_SMART_DOC_IMAGE_RE.sub(_replace, option) for option in option_texts]
    localized_explanation = (
        _SMART_DOC_IMAGE_RE.sub(_replace, explanation) if explanation is not None else None
    )
    localized_answer = map_answer_text(q_data.get('answer', ''), lambda text: _SMART_DOC_IMAGE_RE.sub(_replace, text))
    return localized_content, (localized_options or None), localized_explanation, localized_answer, ordered_indices


async def _evict_expired_doc_sessions() -> None:
    """清理超过 TTL 的文档导入会话及其临时图片。"""
    import time

    now = time.time()
    expired = [
        sid for sid, data in _smart_doc_sessions.items()
        if now - data.get("created_at", now) > _SMART_DOC_SESSION_TTL
    ]
    for sid in expired:
        await _discard_doc_session(sid)
        logger.info("已清理过期文档导入会话: {}", sid)


async def _evict_durable_doc_sessions() -> None:
    """回收数据库中未领取的过期会话及有保护期的孤儿目录。"""
    from sqlalchemy import select, update
    from app.database import async_session_factory

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    removable: set[str] = set()
    async with async_session_factory() as session_db:
        rows = (await session_db.execute(select(SmartDocSession))).scalars().all()
        for row in rows:
            if row.status in {"completed", "cancelled", "expired"}:
                removable.add(row.id)
            elif row.status == "ready" and row.expires_at <= now:
                changed = await session_db.execute(update(SmartDocSession).where(
                    SmartDocSession.id == row.id,
                    SmartDocSession.status == "ready",
                ).values(status="expired"))
                if changed.rowcount == 1:
                    removable.add(row.id)
            elif row.status == "confirming" and row.lease_until and row.lease_until <= now:
                # 租约过期不等于提交失败：先查唯一导入记录，绝不误删进行中图片。
                from app.models.import_record import ImportRecord
                record_id = (await session_db.execute(select(ImportRecord.id).where(
                    ImportRecord.smart_doc_session_id == row.id,
                ))).scalar_one_or_none()
                if record_id is not None:
                    changed = await session_db.execute(update(SmartDocSession).where(
                        SmartDocSession.id == row.id,
                        SmartDocSession.status == "confirming",
                        SmartDocSession.claim_id == row.claim_id,
                    ).values(status="completed", claim_id=None, lease_until=None))
                    if changed.rowcount == 1:
                        removable.add(row.id)
                elif row.expires_at <= now:
                    changed = await session_db.execute(update(SmartDocSession).where(
                        SmartDocSession.id == row.id,
                        SmartDocSession.status == "confirming",
                        SmartDocSession.claim_id == row.claim_id,
                        SmartDocSession.lease_until <= now,
                    ).values(status="expired", claim_id=None, lease_until=None))
                    if changed.rowcount == 1:
                        removable.add(row.id)
        await session_db.commit()
        known_ids = {row.id for row in rows}

    for session_id in removable:
        await complete_thread(_purge_doc_temp_images, session_id)

    orphan_ids = await complete_thread(_expired_doc_orphan_ids, known_ids)
    for session_id in orphan_ids:
        await complete_thread(_purge_doc_temp_images, session_id)


def _expired_doc_orphan_ids(known_ids: set[str]) -> list[str]:
    """Scan filesystem metadata on the cleanup worker, retaining the orphan grace period."""
    root = settings.upload_dir_path / "smart_doc"
    if not root.is_dir():
        return []
    import time as _time
    protection_seconds = _SMART_DOC_SESSION_TTL * 2
    expired = []
    for child in root.iterdir():
        if (child.is_symlink() or not child.is_dir()
                or not re.fullmatch(r"(?:[0-9a-f]{12}|[0-9a-f]{32})", child.name)
                or child.name in known_ids):
            continue
        if _time.time() - child.stat().st_mtime > protection_seconds:
            expired.append(child.name)
    return expired


SOURCE_VERSION_POLICIES = ('analysis_only', 'paper_only', 'pair_merge')


class BatchCreateRequest(BaseModel):
    """批量导入创建请求。策略用 str 而非 Literal：非法值要走产品的 400 中文提示，
    而不是 pydantic 的 422 英文报错。"""
    model_config = {"extra": "forbid"}
    corpus_root: str = Field(..., min_length=1, max_length=500)
    patterns: list[str] = Field(default_factory=lambda: ['*.docx', '*.pdf'], min_length=1,
                                max_length=10)
    source_version_policy: str = Field('analysis_only', max_length=16)
    dedup_scope: Literal['global', 'subject'] = 'global'
    duplicate_policy: Literal['skip', 'keep'] = 'skip'
    subject_id: int = Field(..., strict=True, gt=0)
    tag_ids: list[int] = Field(default_factory=list, max_length=50)
    request_id: str = Field(..., pattern=r'^[0-9a-f]{32}$')
    auto_review: bool = True
    # 把「答案未知」的行也入库（answer_status=unknown，进待补清单供人工补答案）。
    # 默认 False：保持 P3 的「答案未知只记台账、不入库」语义。
    import_unknown_answers: bool = False
    # 科目路由：{"路径前缀": subject_id}，按 rel_path 做目录段边界上的最长前缀匹配；
    # 没命中的文件落回 subject_id。空表就是旧行为。
    subject_map: dict[str, PositiveId] = Field(default_factory=dict)


class SmartDocConfirmRequest(ImportTargets):
    """文档导入确认请求 — 无需重新上传文件。"""
    session_id: str
    selected_indices: list[PositiveId] = Field(..., min_length=1)
    review_version: int | None = Field(default=None, strict=True, ge=1)
    request_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")

    @model_validator(mode="after")
    def require_review_identity(self):
        if (self.review_version is None) != (self.request_id is None):
            raise ValueError("审核版本和请求ID必须同时提供")
        return self


def _smart_doc_record_response(record) -> ApiResponse[ImportResultResponse]:
    """从唯一导入记录重建可重复返回的确认结果。"""
    return ApiResponse.ok(
        data=ImportResultResponse(
            **record_result(record),
        ),
        msg=f"文档导入完成：成功 {record.success_count} 条",
    )


async def _cleanup_unpublished_preview(doc: dict) -> None:
    """A cancelled request also owns its successfully staged preview."""
    try:
        from app.database import async_session_factory
        async with async_session_factory() as verify_db:
            persisted = await verify_db.get(SmartDocSession, doc['session_id'])
    except Exception as verify_exc:
        logger.warning('文档预览提交状态无法核对，保留临时图片待到期回收: {}', verify_exc)
    else:
        if persisted is None:
            await complete_thread(_purge_doc_temp_images, doc['session_id'])


@router.post("/smart-doc", response_model=ApiResponse[SmartParseResponse])
async def smart_doc_import(
    file: UploadFile = File(...),
    current_user: User = Depends(get_admin_user),
):
    """Word/PDF 智能导入 — 上传一次，提取文字+图片，AI 解析。

    返回 session_id，确认时无需再传文件。
    """
    recognition_deadline = asyncio.get_running_loop().time() + settings.SMART_DOC_RECOGNITION_TIMEOUT_SECONDS
    if not file.filename:
        raise BadRequestError("未选择文件")

    suffix = Path(file.filename).suffix.lower()
    source_filename = clean_source_filename(file.filename)
    if not source_filename or len(source_filename) > 255:
        raise BadRequestError("文件名无效或过长")
    content = await read_upload_limited(file, settings.SMART_DOC_MAX_UPLOAD_MB * 1024 * 1024)
    source_format = validate_smart_doc_upload(file.filename, content)
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(content)
        tmp_path = Path(tmp.name)

    doc: dict | None = None
    try:
        await _evict_durable_doc_sessions()
        # 1. 提取文本 + 暂存图片
        if source_format == 'pdf':
            doc = await parse_pdf_document(tmp_path, file.filename, deadline=recognition_deadline)
        else:
            def parse_word():
                nonlocal doc
                # Cancellation settles the worker before unlinking its input;
                # publish ownership before re-raising so outer compensation sees it.
                doc = smart_doc_parser.parse(tmp_path, file.filename)
                return doc
            doc = await complete_thread(parse_word)
        raw_text = doc["text"]

        if not raw_text or len(raw_text.strip()) < 5:
            raise BadRequestError(
                f"文档文字提取失败（仅 {len(raw_text)} 字符）。"
                f"请核对文件是否含题目正文，以及扫描是否清晰。"
            )

        # 2. AI 解析
        from app.services.document_vision import parse_document_text, recognize_document, vision_configured
        remaining = recognition_deadline - asyncio.get_running_loop().time()
        text_timeout = remaining * 0.4 if vision_configured() and doc['image_count'] else remaining
        result = await parse_document_text(raw_text, text_timeout)
        from app.services.document_fidelity import prepare_document_preview
        result = prepare_document_preview(doc, result)
        result = await recognize_document(doc, result, timeout=recognition_deadline-asyncio.get_running_loop().time())
        questions = result["questions"]

        if len(questions) == 0:
            raise BadRequestError(
                f"未能识别出题目（文档共 {len(raw_text)} 字符）。"
                f"可能原因：格式特殊、无明确题型标记。"
                f"建议：复制文字粘贴到「智能识别」标签页。"
            )

        # 3. 预览和确认共用四字段引用清单，顺序与最终 images 数组一致。
        for q in questions:
            _, _, _, _, refs = _localize_question_image_references(q)
            q["image_urls"] = [
                doc["image_urls"][i] for i in refs if i < len(doc["image_urls"])
            ]
            q["session_id"] = doc["session_id"]
            q["defects"] = question_defects(q)

        # 预览与暂存目录共用 session_id；提交行成功后才把 ID 交给客户端。
        from app.database import async_session_factory

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        async with async_session_factory() as session_db:
            session_db.add(SmartDocSession(
                id=doc["session_id"], user_id=current_user.id, status="ready",
                questions=questions, image_urls=doc["image_urls"],
                image_count=doc["image_count"], created_at=now,
                expires_at=now + timedelta(seconds=_SMART_DOC_SESSION_TTL),
                source_filename=source_filename, source_format=source_format,
                source_digest=hashlib.sha256(content).hexdigest(),
                review_state={"required": True},
            ))
            await session_db.commit()

        return ApiResponse.ok(
            data={
                "total_count": result["total_count"],
                "questions": questions,
                "session_id": doc["session_id"],
                "review_available": True,
                "image_urls": doc["image_urls"],
                "image_count": doc["image_count"],
                "expected_count": result.get("expected_count", 0),
                "warning": result.get("warning", ""),
                "mode": result.get("mode", ""),
                "extraction": result.get("extraction", {}),
                "unassigned_image_urls": result.get("unassigned_image_urls", []),
                "blocked_indices": blocked_indices(questions),
            },
        )
    except BaseException:
        # AI 解析/校验失败时，parse() 已写出的会话图片没有确认入口，
        # 必须立刻回收，不能等待下一次请求触发 TTL 清理。
        if doc is not None:
            await settle(_cleanup_unpublished_preview(doc))
        raise
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


async def confirm_document_session(
    body: SmartDocConfirmRequest,
    current_user: User,
    *,
    backup: bool = True,
    import_unknown_answers: bool = False,
):
    """确认导入的内部实现。`backup` 只允许由进程内调用方决定。

    复审 C-3：把 `backup` 写在路由处理函数的签名上，FastAPI 会把它暴露成 query
    参数，`?backup=false` 就能从 HTTP 侧关掉"确认前自动备份 / 备份失败即不写入"。
    因此路由只做鉴权并固定 `backup=True`，批次执行器显式传 `False`（它自己打备份点）。

    `import_unknown_answers` 走同一套规矩：**只由批次执行器**按批次开关传进来，
    HTTP 路径恒为 False。开着它时仅"答案未知"的行可以绕过审核/答案闸门，
    题目以 answer_status=unknown 落库（待补），练习抽题会自动跳过。
    """
    await _evict_expired_doc_sessions()
    from sqlalchemy import select, update
    from app.database import async_session_factory
    from app.models.import_record import ImportRecord

    from copy import deepcopy
    from app.services import document_review as review
    reviewed_batch = body.review_version is not None
    record_session_id = (uuid5(NAMESPACE_URL, f"doc-review:{body.session_id}:{body.request_id}").hex
                         if reviewed_batch else body.session_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with async_session_factory() as lookup_db:
        stored = await lookup_db.get(SmartDocSession, body.session_id)
        prior_record = (await lookup_db.execute(
            select(ImportRecord).where(ImportRecord.smart_doc_session_id == record_session_id)
        )).scalar_one_or_none() if stored is not None else None

    if stored is not None and stored.user_id != current_user.id:
        raise NotFoundError("文档导入会话不存在")
    receipt = ((stored.review_state or {}).get('batches', {}).get(body.request_id)
               if stored is not None and reviewed_batch else None)
    if receipt and receipt['parameters'] != review.batch_parameters(body):
        raise BadRequestError("同一请求ID已使用不同审核参数")
    if stored is not None and prior_record is not None and reviewed_batch:
        if not receipt or receipt['status'] != 'completed':
            raise BadRequestError("确认结果需要核对，请查询草稿状态")
        return _smart_doc_record_response(prior_record)
    if stored is not None and not reviewed_batch and (stored.review_state or {}):
        raise BadRequestError("请使用审核草稿版本确认，不能绕过人工审核")
    if stored is not None and prior_record is not None:
        if (stored.selected_indices != body.selected_indices
                or stored.subject_id != body.subject_id
                or (stored.tag_ids or []) != body.tag_ids):
            raise BadRequestError("会话已使用不同参数确认")
        return _smart_doc_record_response(prior_record)
    if stored is not None and stored.status == "confirming":
        if (stored.lease_until is None or stored.lease_until > now
                or stored.expires_at <= now):
            raise BadRequestError("文档导入正在确认，请稍后查询状态")
        if (stored.selected_indices != body.selected_indices
                or stored.subject_id != body.subject_id
                or (stored.tag_ids or []) != body.tag_ids):
            raise BadRequestError("会话已使用不同参数确认")
        async with async_session_factory() as reclaim_db:
            reclaimed = await reclaim_db.execute(update(SmartDocSession).where(
                SmartDocSession.id == body.session_id,
                SmartDocSession.status == "confirming",
                SmartDocSession.claim_id == stored.claim_id,
                SmartDocSession.lease_until <= now,
            ).values(status="ready", claim_id=None, lease_until=None))
            await reclaim_db.commit()
        if reclaimed.rowcount != 1:
            raise BadRequestError("文档导入正在确认，请稍后查询状态")
        stored.status = "ready"
    if stored is not None and (stored.status != "ready" or stored.expires_at <= now):
        raise BadRequestError("会话已过期，请重新上传文件")

    session = ({"user_id": stored.user_id, "questions": stored.questions}
               if stored is not None else _smart_doc_sessions.get(body.session_id))
    if session is None:
        raise BadRequestError("会话已过期，请重新上传文件")
    if session.get("user_id") != current_user.id:
        raise NotFoundError("文档导入会话不存在")

    if reviewed_batch:
        if stored is None:
            raise BadRequestError("审核草稿不存在，请重新预览")
        review.writable(stored, body.review_version)
    questions = review.effective(stored) if reviewed_batch else session["questions"]
    indices = body.selected_indices
    if (
        len(set(indices)) != len(indices)
        or any(index < 1 or index > len(questions) for index in indices)
    ):
        if stored is None:
            await _discard_doc_session(body.session_id)
        raise BadRequestError("选中题目序号无效")

    selected = [questions[index - 1] for index in indices]
    for index, q_data in zip(indices, selected):
        defects = question_defects(q_data)
        if defects:
            # 行级内容缺陷点名到题号：其余选中行不受牵连，去掉该行即可继续。
            raise BadRequestError(f"第{index}题{defect_reason(defects)}")
        if reviewed_batch and q_data['imported']:
            raise BadRequestError("该题已导入，不能重复导入")
        # 批次显式选了"答案未知也入库"时，只有那类行可以绕过审核/答案两道闸门；
        # 其余行（缺选项、需人工核验、答案已知但未审核）照旧拒绝。
        unknown_row = import_unknown_answers and not has_known_answer(
            q_data.get("answer", ""), q_data.get("type", 1))
        if reviewed_batch and q_data['answer_status'] != 'reviewed' and not unknown_row:
            raise BadRequestError("选中题目必须先完成人工审核")
        if not unknown_row:
            require_known_import_answer(q_data.get("answer", ""), q_data.get("type", 1))
        if q_data.get("uncertain") and not unknown_row:
            raise BadRequestError("文档包含不确定答案，需先人工核验；请跳过该题或改用可编辑导入")

    # 在任何落盘之前完成全局索引 -> 题目局部索引的映射及源文件校验。
    # 这样图片不存在/AI 幻觉了图片编号时，不会产生半成品题目或残留文件。
    prepared: list[tuple[dict, str, list[str] | None, str | None, object, list[tuple[int, bytes]]]] = []
    for q_data in selected:
        content, options, explanation, answer, image_indices = _localize_question_image_references(q_data)
        image_data: list[tuple[int, bytes]] = []
        for global_index in image_indices:
            src = _doc_temp_image_path(body.session_id, global_index)
            if not src.is_file():
                if stored is None:
                    await _discard_doc_session(body.session_id)
                raise BadRequestError(f"题目引用的图片不存在: img:{global_index}")
            if reviewed_batch:
                root = settings.upload_dir_path.resolve()
                if any(part.is_symlink() for part in (src, src.parent, src.parent.parent)) or not src.resolve().is_relative_to(root):
                    raise BadRequestError("图片路径不安全")
            image_data.append((global_index, await asyncio.to_thread(src.read_bytes)))
        prepared.append((q_data, content, options, explanation, answer, image_data))

    async with async_session_factory() as validation_db:
        validated_subject_id, _ = await resolve_import_targets(validation_db, body.subject_id, body.tag_ids)
        for item, content, options, explanation, answer, _ in prepared:
            build_import_question(question_type=item.get("type", 1), subject_id=validated_subject_id,
                difficulty=item.get("difficulty", 3), content=content, options=options,
                answer=answer, explanation=explanation, tags=[],
                allow_unknown_answer=import_unknown_answers)

    claim_id = uuid4().hex
    if stored is not None:
        claim_now = datetime.now(timezone.utc).replace(tzinfo=None)
        review_state = deepcopy(stored.review_state or {})
        if reviewed_batch:
            batches = review_state.setdefault('batches', {})
            if body.request_id not in batches and len(batches) >= 1000:
                raise BadRequestError("确认次数超过草稿预算，请重新建立草稿")
            batches[body.request_id] = {'parameters': review.batch_parameters(body),
                                       'record_key': record_session_id, 'status': 'confirming'}
        async with async_session_factory() as claim_db:
            claimed = await claim_db.execute(
                update(SmartDocSession).where(
                    SmartDocSession.id == body.session_id,
                    SmartDocSession.user_id == current_user.id,
                    SmartDocSession.status == "ready",
                    SmartDocSession.expires_at > claim_now,
                    SmartDocSession.review_version == (body.review_version if reviewed_batch else stored.review_version),
                ).values(
                    status="confirming", claim_id=claim_id,
                    lease_until=claim_now + timedelta(minutes=10),
                    selected_indices=indices, subject_id=body.subject_id,
                    tag_ids=body.tag_ids,
                    **({'review_state': review_state} if reviewed_batch else {}),
                )
            )
            await claim_db.commit()
        if claimed.rowcount != 1:
            raise BadRequestError("文档导入正在确认或审核版本已变化，请重新查询状态")
        if reviewed_batch:
            stored.review_state = review_state

    from app.services.image_service import image_service

    from app.models.question import Question
    from app.models.import_record import ImportRecord
    from app.services.backup_service import backup_service

    record_filename = (
        stored.source_filename if stored is not None and stored.source_filename
        else f"doc-import:{body.session_id}:{uuid4().hex}"
    )
    record_format = (
        stored.source_format if stored is not None and stored.source_format else "unknown"
    )
    created_assets: dict[int, list[str]] = {}
    import_id: int | None = None
    try:
        # 批次执行器自己按顶层目录/每 N 份打备份点，逐份确认不再各备份一次；
        # 手工确认仍走默认 True，"备份失败即不写入"的门禁语义未变。
        backup_record = (await backup_service.create(note="文档智能导入前备份")
                         if backup else None)
        async with async_session_factory() as session_db:
            from app.services.image_lifecycle import fence
            await fence(session_db)
            target_subject_id, tags = await resolve_import_targets(
                session_db, body.subject_id, body.tag_ids,
            )
            persisted: list[tuple[Question, list[bytes]]] = []
            for q_data, content, options, explanation, answer, image_data in prepared:
                question_type = q_data.get("type", 1)
                q = build_import_question(
                    question_type=question_type,
                    subject_id=target_subject_id,
                    difficulty=q_data.get("difficulty", 3),
                    content=content,
                    options=options,
                    answer=answer,
                    explanation=explanation,
                    tags=tags,
                    images=[],
                    allow_unknown_answer=import_unknown_answers,
                )
                session_db.add(q)
                persisted.append((q, [data for _, data in image_data]))

            # 只有取得真实题目 ID 后才写永久图片，彻底杜绝 q/0 残留。
            await session_db.flush()
            for q, images in persisted:
                attempted_paths: list[str] = []
                created_assets[q.id] = attempted_paths
                saved_paths: list[str] = []
                for local_index, image_bytes in enumerate(images):
                    rel_path = await image_service.save_bytes_tracked(
                        image_bytes, q.id, local_index, attempted_paths,
                    )
                    saved_paths.append(rel_path)
                q.images = saved_paths
                from app.services.image_lifecycle import register_bound
                await register_bound(session_db, saved_paths)

            record = ImportRecord(
                filename=record_filename,
                smart_doc_session_id=record_session_id if stored is not None else None,
                **audit_fields(owner_id=current_user.id,
                    source_digest=stored.source_digest if stored is not None and stored.source_digest else snapshot_digest(session["questions"]),
                    source_kind="file" if stored is not None and stored.source_digest else "draft_snapshot", backup=backup_record),
                format=record_format,
                total_count=len(persisted),
                success_count=len(persisted),
                fail_count=0,
                backup_path=str(backup_record.path) if backup_record else None,
            )
            session_db.add(record)
            await session_db.flush()
            import_id = record.id
            if stored is not None:
                owner_claim = (await session_db.execute(select(SmartDocSession.claim_id).where(
                    SmartDocSession.id == body.session_id,
                ))).scalar_one_or_none()
                if owner_claim != claim_id:
                    raise BadRequestError("文档导入确认租约已转移")
            if reviewed_batch:
                finished = await session_db.execute(update(SmartDocSession).where(
                    SmartDocSession.id == body.session_id,
                    SmartDocSession.claim_id == claim_id,
                    SmartDocSession.review_version == body.review_version,
                ).values(**review.complete_batch(stored, body, claim_id)))
                if finished.rowcount != 1:
                    raise BadRequestError("审核确认租约或版本已变化")
            await session_db.commit()
    except BaseException as exc:
        committed = await _reconcile_smart_doc_commit(
            async_session_factory, import_id, record_filename,
            record_session_id if stored is not None else None,
            created_assets, image_service,
        )
        if stored is not None:
            async with async_session_factory() as state_db:
                await state_db.execute(update(SmartDocSession).where(
                    SmartDocSession.id == body.session_id,
                    SmartDocSession.claim_id == claim_id,
                ).values(status="completed" if committed else "ready",
                         lease_until=None, claim_id=None))
                await state_db.commit()
        if not committed or not isinstance(exc, Exception):
            raise
        logger.warning("文档导入提交已完成但响应阶段失败，返回持久化结果: {}", exc)
    finally:
        if stored is None:
            await _discard_doc_session(body.session_id)

    if stored is not None:
        if reviewed_batch:
            async with async_session_factory() as state_db:
                final_state = await state_db.get(SmartDocSession, body.session_id)
                finished_all = final_state.status == 'completed'
            if finished_all:
                await complete_thread(_purge_doc_temp_images, body.session_id)
        else:
            async with async_session_factory() as state_db:
                await state_db.execute(update(SmartDocSession).where(
                    SmartDocSession.id == body.session_id,
                ).values(status="completed", lease_until=None, claim_id=None))
                await state_db.commit()
            await complete_thread(_purge_doc_temp_images, body.session_id)

    return ApiResponse.ok(
        data=ImportResultResponse(
            import_id=import_id,
            filename=record_filename,
            format=record_format,
            total=len(prepared),
            success=len(prepared),
            fail=0,
            backup_id=backup_record.id if backup_record else None,
        ),
        msg=f"文档导入完成：成功 {len(prepared)} 条",
    )


@router.post("/smart-doc/confirm", response_model=ApiResponse[ImportResultResponse])
async def smart_doc_confirm(
    body: SmartDocConfirmRequest,
    current_user: User = Depends(get_admin_user),
):
    """确认导入文档题目 — 仅需 session_id + 选中的题目序号。手工路径永远先备份。"""
    return await confirm_document_session(body, current_user, backup=True)


async def _reconcile_smart_doc_commit(
    session_factory, import_id: int | None, record_filename: str,
    record_session_id: str | None,
    created_assets: dict[int, list[str]], image_service,
) -> bool:
    """核对不明提交结果；只删除本次未被持久题目引用的唯一文件。"""
    from sqlalchemy import select
    from app.models.question import Question
    from app.models.import_record import ImportRecord

    try:
        async with session_factory() as verify_session:
            record_exists = import_id is not None and (
                await verify_session.execute(
                    select(ImportRecord.id).where(
                        ImportRecord.id == import_id,
                        (ImportRecord.smart_doc_session_id == record_session_id
                         if record_session_id is not None
                         else ImportRecord.filename == record_filename),
                    )
                )
            ).scalar_one_or_none() is not None
            rows = (await verify_session.execute(
                select(Question.id, Question.images).where(Question.id.in_(created_assets))
            )).all() if created_assets else []
            persisted_images = {question_id: set(images or []) for question_id, images in rows}
    except Exception as exc:
        logger.warning("文档导入提交状态无法核对，保留图片待对账: {}", exc)
        return False

    # SQLite 回滚后记录 ID 可复用；会话唯一键（旧内存会话使用随机文件名）
    # 与题目引用都要匹配。无图导入也能凭记录唯一键判断提交结果。
    committed = (
        record_exists
        and bool(created_assets)
        and all(
            question_id in persisted_images
            and all(path in persisted_images[question_id] for path in paths)
            for question_id, paths in created_assets.items()
        )
    )
    if committed:
        return True
    for question_id, paths in created_assets.items():
        for path in paths:
            if path in persisted_images.get(question_id, set()):
                continue
            try:
                from app.services.image_lifecycle import enqueue_for_recovery, reap
                await enqueue_for_recovery(session_factory, [path])
                await reap(session_factory,image_service)
            except Exception as exc:
                logger.warning("文档导入失败后图片已保留待对账: {} — {}", path, exc)
    return False


@router.get("/smart-doc/{session_id}", response_model=ApiResponse[dict])
async def get_smart_doc_status(
    session_id: str,
    current_user: User = Depends(get_admin_user),
):
    """按原 session_id 查询确认状态；提交结果由唯一导入记录重建。"""
    from sqlalchemy import select
    from app.database import async_session_factory
    from app.models.import_record import ImportRecord

    async with async_session_factory() as session_db:
        row = await session_db.get(SmartDocSession, session_id)
        if row is None or row.user_id != current_user.id:
            raise NotFoundError("文档导入会话不存在")
        record = (await session_db.execute(select(ImportRecord).where(
            ImportRecord.smart_doc_session_id == session_id,
        ))).scalar_one_or_none()
        result = _smart_doc_record_response(record).data.model_dump() if record else None
        status = "completed" if record else row.status
        if status == "ready" and row.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None):
            status = "expired"
        return ApiResponse.ok(data={
            "session_id": session_id, "status": status, "result": result,
            "confirmation": {
                "selected_indices": row.selected_indices,
                "subject_id": row.subject_id,
                "tag_ids": row.tag_ids or [],
            } if row.selected_indices is not None else None,
        })


@router.delete("/smart-doc/{session_id}", response_model=ApiResponse[dict])
async def cancel_smart_doc_import(
    session_id: str,
    current_user: User = Depends(get_admin_user),
):
    """取消文档智能导入并立即回收该会话的临时图片。"""
    from app.database import async_session_factory

    async with async_session_factory() as session_db:
        row = await session_db.get(SmartDocSession, session_id)
        if row is not None:
            if row.user_id != current_user.id:
                raise NotFoundError("文档导入会话不存在")
            # 状态判断与图片回收只有一条路：release_document_session（批次执行器同用它）。
            if not await release_document_session(session_id, user_id=current_user.id):
                raise BadRequestError("文档导入正在确认或已结束，不能取消")
            return ApiResponse.ok(data={"session_id": session_id}, msg="文档导入已取消")

    session = _smart_doc_sessions.get(session_id)
    if session is None:
        raise NotFoundError("文档导入会话不存在")
    if session.get("user_id") != current_user.id:
        raise NotFoundError("文档导入会话不存在")
    _smart_doc_sessions.pop(session_id, None)
    await complete_thread(_purge_doc_temp_images, session_id)
    return ApiResponse.ok(data={"session_id": session_id}, msg="文档导入已取消")


# Human review never reruns extraction or AI. The original snapshot stays immutable.
from app.services.document_review import DocumentDraftSaveRequest, DocumentDraftReviewRequest


@router.get("/smart-doc/{session_id}/draft", response_model=ApiResponse[dict])
async def get_document_draft(session_id: str, current_user: User = Depends(get_admin_user)):
    from app.database import async_session_factory
    from app.services import document_review as review
    async with async_session_factory() as db:
        return ApiResponse.ok(data=review.snapshot(await review.owned(db, session_id, current_user)))


@router.put("/smart-doc/{session_id}/draft", response_model=ApiResponse[dict])
async def save_document_draft(session_id: str, body: DocumentDraftSaveRequest,
                              current_user: User = Depends(get_admin_user)):
    from app.database import async_session_factory
    from app.services import document_review as review
    async with async_session_factory() as db:
        row = await review.owned(db, session_id, current_user)
        return ApiResponse.ok(data=await review.change(db, row, body))


@router.post("/smart-doc/{session_id}/draft/review", response_model=ApiResponse[dict])
async def review_document_question(session_id: str, body: DocumentDraftReviewRequest,
                                   current_user: User = Depends(get_admin_user)):
    from app.database import async_session_factory
    from app.services import document_review as review
    async with async_session_factory() as db:
        row = await review.owned(db, session_id, current_user)
        return ApiResponse.ok(data=await review.change(db, row, body, mark_reviewed=True))


@router.post("/smart-doc/{session_id}/draft/split", response_model=ApiResponse[dict])
async def preview_document_solution_split(session_id: str, body: DocumentDraftSaveRequest,
                                           current_user: User = Depends(get_admin_user)):
    from app.database import async_session_factory
    from app.services import document_review as review
    async with async_session_factory() as db:
        row = await review.owned(db, session_id, current_user)
        return ApiResponse.ok(data=review.preview_solution_split(row, body))


# ---------------------------------------------------------------------------
# 批量导入外壳（P3）：编排既有预览/确认链路，不新建写入路径
# ---------------------------------------------------------------------------

_batch_tasks: set[asyncio.Task] = set()


async def _spawn_batch(batch_id: str) -> None:
    """把批次交给后台执行器；进程重启后由 resume 接管，状态以台账为准。"""
    from app.services.import_batch import worker

    lease = await maintenance_coordinator.begin_batch(batch_id)

    async def _run() -> None:
        try:
            await lease.adopt()
            await worker.run_batch(batch_id, generation=uuid4().hex)
        finally:
            await lease.release()

    try:
        task = asyncio.create_task(_run(), name=f"import-batch:{batch_id}")
    except BaseException:
        await lease.release()
        raise
    _batch_tasks.add(task)

    def _settled(finished: asyncio.Task) -> None:
        _batch_tasks.discard(finished)
        if finished.cancelled():
            logger.warning('批次执行任务被取消: {}', batch_id)
            return
        error = finished.exception()
        if error is not None:
            # 双执行器竞争（claim 失败）正是会走到这里：状态仍返回 200，
            # 但"没人推进这个批次"必须留在日志里，不能静默死掉（复审 M-11）。
            logger.error('批次执行任务异常退出: {} — {}', batch_id, error)

    task.add_done_callback(_settled)


@router.post("/batch", response_model=ApiResponse[dict])
async def create_import_batch(body: BatchCreateRequest,
                              current_user: User = Depends(get_admin_user)):
    """规划并落台账。创建本身不开跑——1201 份的批量导入必须是显式动作。"""
    from app.database import async_session_factory
    from app.services.import_batch import queries, service

    root = Path(body.corpus_root)
    if not root.is_dir():
        raise BadRequestError("语料目录不存在或不是目录；批量导入只接受已存在的目录")
    if body.source_version_policy not in SOURCE_VERSION_POLICIES:
        raise BadRequestError(
            f"source_version_policy 只能是 {'/'.join(SOURCE_VERSION_POLICIES)}，"
            f"收到 {body.source_version_policy!r}")
    async with async_session_factory() as db:
        await resolve_import_targets(db, body.subject_id, body.tag_ids)
        batch = await service.create_batch(
            db, user=current_user, corpus_root=str(root), patterns=tuple(body.patterns),
            source_version_policy=body.source_version_policy, dedup_scope=body.dedup_scope,
            duplicate_policy=body.duplicate_policy, subject_id=body.subject_id,
            tag_ids=body.tag_ids, request_id=body.request_id, auto_review=body.auto_review,
        import_unknown_answers=body.import_unknown_answers,
            subject_map=dict(body.subject_map or {}))
        return ApiResponse.ok(data=await queries.batch_view(db, batch.id))


@router.get("/batch", response_model=ApiResponse[dict])
async def list_import_batches(status: str | None = None,
                              limit: int = Query(default=50, ge=1, le=200),
                              offset: int = Query(default=0, ge=0),
                              current_user: User = Depends(get_current_user)):
    """按状态列批次（走 ix_import_batch_queue）。崩溃或重启后先用它找回批次 id。"""
    from app.database import async_session_factory
    from app.services.import_batch import queries

    async with async_session_factory() as db:
        batches, total = await queries.batches_view(db, current_user.id, status=status,
                                                    limit=limit, offset=offset)
    return ApiResponse.ok(data={"batches": batches, "total": total,
                                 "limit": limit, "offset": offset})


@router.get("/batch/{batch_id}", response_model=ApiResponse[dict])
async def get_import_batch_status(batch_id: str,
                                  current_user: User = Depends(get_current_user)):
    from app.database import async_session_factory
    from app.services.import_batch import queries

    async with async_session_factory() as db:
        view = await queries.batch_view(db, batch_id)
    if view is None or await _batch_owner_mismatch(batch_id, current_user):
        raise NotFoundError("批次不存在")
    return ApiResponse.ok(data=view)


@router.get("/batch/{batch_id}/items", response_model=ApiResponse[dict])
async def list_import_batch_items(batch_id: str, status: str | None = None,
                                  limit: int = Query(default=200, ge=1, le=1000),
                                  offset: int = Query(default=0, ge=0),
                                  current_user: User = Depends(get_current_user)):
    from app.database import async_session_factory
    from app.services.import_batch import queries

    async with async_session_factory() as db:
        if await queries.batch_view(db, batch_id) is None or await _batch_owner_mismatch(
                batch_id, current_user):
            raise NotFoundError("批次不存在")
        items, total = await queries.items_view(db, batch_id, status=status,
                                                limit=limit, offset=offset)
    return ApiResponse.ok(data={"items": items, "total": total,
                                "limit": limit, "offset": offset})


@router.post("/batch/{batch_id}/cancel", response_model=ApiResponse[dict])
async def cancel_import_batch(batch_id: str, current_user: User = Depends(get_admin_user)):
    """只置意图位：正在处理的那一份跑完当前边界才停，台账不丢。"""
    from app.database import async_session_factory
    from app.services.import_batch import queries, worker

    async with async_session_factory() as db:
        batch = await worker.cancel_batch(db, batch_id, current_user)
        return ApiResponse.ok(data=await queries.batch_view(db, batch.id))


@router.post("/batch/{batch_id}/resume", response_model=ApiResponse[dict])
async def resume_import_batch(batch_id: str, current_user: User = Depends(get_admin_user)):
    from app.database import async_session_factory
    from app.services.import_batch import queries, worker

    async with async_session_factory() as db:
        batch = await queries.batch_view(db, batch_id)
        if batch is None or await _batch_owner_mismatch(batch_id, current_user):
            raise NotFoundError("批次不存在")
        if batch["status"] in ("completed", "failed"):
            raise BadRequestError("批次已结束；如需重跑请新建批次（未变文件会自动跳过）")
        from app.models.import_batch import ImportBatch

        row = await db.get(ImportBatch, batch_id)
        # 复审 N-1：互斥全部押在批次租约上（件级认领只是"在飞事实"，不是锁），
        # 所以守卫必须**只看租约**，不能看状态：cancelling 的批次里旧执行器可能还活着
        # 并且正在处理某一件，此时把它改回 queued 就是让第二个执行器进同一件。
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if row.lease_until is not None and row.lease_until > now:
            remaining = int((row.lease_until - now).total_seconds())
            raise BadRequestError(
                f"批次仍被执行器持有（状态 {row.status}），请等租约到期后再续跑"
                f"（约 {max(remaining, 1)} 秒）")
        row.status = "queued"
        row.finished_at = None
        row.claim_token = None
        row.lease_until = None
        await db.commit()
    await _spawn_batch(batch_id)
    async with async_session_factory() as db:
        return ApiResponse.ok(data=await queries.batch_view(db, batch_id))


async def _batch_owner_mismatch(batch_id: str, user: User) -> bool:
    from sqlalchemy import select

    from app.database import async_session_factory
    from app.models.import_batch import ImportBatch

    async with async_session_factory() as db:
        owner_id = (await db.execute(select(ImportBatch.user_id).where(
            ImportBatch.id == batch_id))).scalar_one_or_none()
    return owner_id is not None and owner_id != user.id
