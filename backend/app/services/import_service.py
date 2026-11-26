"""导入服务 — 预览、确认导入、SHA256 去重。

流程:
  1. preview_import(): 解析文件，生成预览数据（含唯一 token）
  2. confirm_import(): 先备份 → 事务写入 → 去重过滤
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_factory
from app.config import settings
from app.models.question import Question
from app.models.import_record import ImportRecord
from app.exceptions import BadRequestError, PayloadTooLargeError, ValidationError
from app.models.tag import Tag
from app.services.backup_service import backup_service
from app.services.image_service import ImageService, image_service
from app.services.image_validation import validate_image
from app.services.answer_format import has_known_answer
from app.schemas.question import QuestionCreate
from app.services.question_images import validate_image_references
from app.services.import_commit import resolve_import_targets
from app.services.question_image_fields import question_image_texts
from app.schemas.import_schema import QuickImportQuestion, FileImportSelection, FileDedupOptions, ImportTargets
from app.services.question_fingerprint import canonical_base_hash
from app.services.import_audit import source_filename, audit_fields
from app.services.import_dedup import (
    fingerprint_question, parsed_image_digests, persisted_image_digests,
)
from app.services.parsers.base_parser import ParseResult, ParsedQuestion
from app.services.parsers.csv_parser import CsvParser
from app.services.parsers.excel_parser import ExcelParser
from app.services.parsers.json_parser import JsonParser
from app.services.parsers.word_parser import WordParser


# 格式 → 解析器映射
# 注意：旧版 .xls / .doc 为二进制格式，openpyxl / python-docx 均不支持，明确拒绝
_PARSER_MAP: dict[str, type] = {
    "csv": CsvParser,
    "xlsx": ExcelParser,
    "json": JsonParser,
    "docx": WordParser,
}

_LEGACY_FORMATS = {"xls", "doc"}


class ImportService:
    """题目导入服务。

    支持 CSV / Excel / JSON / Word 四种格式的预览与确认导入。
    """

    MAX_FILE_SIZE: int = settings.IMPORT_MAX_UPLOAD_MB * 1024 * 1024

    # ----------------------------------------------------------------
    # 预览
    # ----------------------------------------------------------------

    async def preview(
        self,
        file_path: Path,
        format: str,
        csv_encoding: str = "auto",
        csv_delimiter: str = "auto",
        subject_id: int | None = None,
        dedup_scope: str = 'global',
        duplicate_policy: str = 'skip',
    ) -> dict[str, Any]:
        """解析文件并返回预览数据。

        Args:
            file_path: 上传文件路径。
            format: 文件格式 (csv/xlsx/json/docx)。

        Returns:
            {
                "filename": str,
                "format": str,
                "total_count": int,
                "items": [{"token": str, "row": int, "type": int, "content": str, ...}],
                "duplicates": [str, ...],  # token 列表
            }
        """
        file_path = Path(file_path)
        try:
            FileDedupOptions(dedup_scope=dedup_scope, duplicate_policy=duplicate_policy)
            ImportTargets(subject_id=subject_id)
        except ValueError as exc:
            raise BadRequestError('去重策略或目标科目无效') from exc

        # 文件大小检查
        if file_path.stat().st_size > self.MAX_FILE_SIZE:
            raise PayloadTooLargeError(f"文件大小超过限制 ({self.MAX_FILE_SIZE // 1024 // 1024}MB)")

        # 获取解析器
        parse_result = await asyncio.to_thread(
            self._parse_file, file_path, format, csv_encoding, csv_delimiter,
        )
        source_fingerprint = await asyncio.to_thread(
            self._source_fingerprint, file_path, format, csv_encoding, csv_delimiter,
            dedup_scope, duplicate_policy, subject_id,
        )
        parsed_questions = parse_result.questions
        if not parsed_questions and not parse_result.errors:
            raise BadRequestError("文件中没有可导入的题目")

        # 构建预览数据
        items: list[dict[str, Any]] = []
        duplicates: list[str] = []

        # 批量查重：一次查询所有已存在的哈希（避免逐题开 session 的 N+1 开销）
        all_hashes = await asyncio.to_thread(lambda: [self._compute_hash(pq) for pq in parsed_questions])
        legacy_hashes = [self._legacy_hash(pq) for pq in parsed_questions]
        candidates = await self._load_duplicate_candidates(all_hashes + legacy_hashes)
        image_digest_cache: dict[int, tuple[str, ...] | None] = {}
        seen = {}

        for pq, content_hash in zip(parsed_questions, all_hashes):
            token = f"row_{pq.row_index}"
            image_error = await asyncio.to_thread(self._image_error, pq)

            # 检查是否与已有题目重复
            target = subject_id if subject_id is not None else pq.subject_id
            target = target if target is not None else settings.IMPORT_DEFAULT_SUBJECT_ID
            if dedup_scope == 'subject' and (type(target) is not int or target <= 0):
                raise BadRequestError('同科目去重需要明确的目标科目，请选择科目后重新预览')
            candidate = copy.copy(pq); candidate.subject_id = target
            is_dup = (
                image_error is None
                and await self._matches_duplicate(
                    candidate, content_hash, candidates, image_digest_cache, dedup_scope,
                )
            )
            scope_key = (target if dedup_scope == 'subject' else None, content_hash)
            duplicate_of_row = None
            try:
                canonical_base_hash(pq.content, pq.type, pq.options, pq.answer)
                identity_known = True
            except (ValueError, TypeError): identity_known = False
            if image_error is None and identity_known:
                duplicate_of_row = seen.get(scope_key)
                seen.setdefault(scope_key, pq.row_index)
                is_dup = is_dup or duplicate_of_row is not None

            item = {
                "token": token,
                "row": pq.row_index,
                "type": pq.type,
                "subject_id": pq.subject_id,
                "difficulty": pq.difficulty,
                "content": pq.content[:200],
                "content_full": pq.content,
                "options": pq.options,
                "answer": pq.answer,
                "explanation": pq.explanation,
                "image_count": len(pq.images),
                "content_hash": content_hash,
                "is_duplicate": is_dup,
                "duplicate_of_row": duplicate_of_row,
                "uncertain": pq.uncertain or not has_known_answer(pq.answer, pq.type),
                "image_error": image_error,
                "image_urls": await asyncio.to_thread(self._preview_images, pq),
            }
            items.append(item)

            if is_dup:
                duplicates.append(token)

        return {
            "filename": file_path.name,
            "format": format,
            "source_fingerprint": source_fingerprint,
            "total_count": len(items),
            "items": items,
            "duplicate_count": len(duplicates),
            "duplicates": duplicates,
            "dedup_scope": dedup_scope,
            "duplicate_policy": duplicate_policy,
            "parse_error_count": len(parse_result.errors),
            "parse_errors": [
                {"row": issue.row, "reason": issue.reason}
                for issue in parse_result.errors
            ],
        }

    # ----------------------------------------------------------------
    # 确认导入
    # ----------------------------------------------------------------

    async def confirm(
        self,
        file_path: Path,
        format: str,
        selected_tokens: list[str],
        subject_id: int | None = None,
        tag_ids: list[int] | None = None,
        csv_encoding: str = "auto",
        csv_delimiter: str = "auto",
        expected_source_fingerprint: str | None = None,
        edited_questions: list[QuickImportQuestion] | None = None,
        original_filename: str | None = None,
        owner_id: int | None = None,
        dedup_scope: str = 'global',
        duplicate_policy: str = 'skip',
    ) -> dict[str, Any]:
        """确认导入选中的题目。

        流程:
          1. 备份数据库
          2. 重新解析文件
          3. 在事务中写入（去重过滤）
          4. 记录导入日志

        Args:
            file_path: 上传文件路径。
            format: 文件格式。
            selected_tokens: 用户选中的预览 token 列表。
            subject_id: 导入时覆盖的科目 ID。
            tag_ids: 导入时附加的标签 ID 列表。

        Returns:
            {"filename": str, "total": int, "success": int, "fail": int, "duplicates_skipped": int}
        """
        file_path = Path(file_path)
        try:
            selection = FileImportSelection(selected_tokens=selected_tokens, subject_id=subject_id, tag_ids=tag_ids if tag_ids is not None else [],
                dedup_scope=dedup_scope, duplicate_policy=duplicate_policy)
        except ValueError as exc:
            raise BadRequestError("导入选择或目标参数无效") from exc
        tag_ids = selection.tag_ids
        record_filename = source_filename(original_filename or file_path.name)


        if file_path.stat().st_size > self.MAX_FILE_SIZE:
            raise PayloadTooLargeError(f"文件大小超过限制 ({self.MAX_FILE_SIZE // 1024 // 1024}MB)")

        if expected_source_fingerprint is not None:
            actual_fingerprint = await asyncio.to_thread(
                self._source_fingerprint, file_path, format, csv_encoding, csv_delimiter,
                dedup_scope, duplicate_policy, subject_id,
            )
            if actual_fingerprint != expected_source_fingerprint:
                raise BadRequestError("确认导入的文件或解析设置与预览文件不一致，请重新预览")

        # 先解析，格式/编码错误不能在建立备份后才暴露。
        parse_result = await asyncio.to_thread(
            self._parse_file, file_path, format, csv_encoding, csv_delimiter,
        )
        all_parsed = parse_result.questions
        selected_set = set(selected_tokens)
        available_tokens = {f"row_{pq.row_index}" for pq in all_parsed}
        missing_tokens = selected_set - available_tokens
        if missing_tokens:
            raise BadRequestError(
                f"预览所选题目在当前文件中不存在或解析失败：{', '.join(sorted(missing_tokens))}"
            )

        all_parsed = [copy.deepcopy(q) for q in all_parsed if f"row_{q.row_index}" in selected_set]
        targets = {}
        async with async_session_factory() as validation_db:
            for pq in all_parsed:
                target = subject_id if subject_id is not None else pq.subject_id
                if target is not None and type(target) is not int:
                    raise BadRequestError("源科目 ID 必须为正整数")
                if target not in targets:
                    targets[target], _ = await resolve_import_targets(validation_db, target, tag_ids)
                pq.subject_id = targets[target]

        if edited_questions is not None:
            if not expected_source_fingerprint:
                raise BadRequestError("复核确认必须携带文件指纹")
            edit_map = {q.token: q for q in edited_questions}
            if (len(selected_tokens) != len(selected_set) or not selected_set
                    or len(edit_map) != len(edited_questions) or set(edit_map) != selected_set):
                raise BadRequestError("复核题目必须与所选 token 逐项对应且不得重复")
            reviewed = []
            for original in all_parsed:
                edit = edit_map.get(f"row_{original.row_index}")
                if edit is None:
                    continue
                if (original.uncertain or not has_known_answer(original.answer, original.type)) and not edit.answer_reviewed:
                    raise BadRequestError(f"第 {original.row_index} 行答案需人工核验")
                pq = copy.deepcopy(original)
                pq.content = edit.content_full
                if not pq.content.strip():
                    raise BadRequestError("复核题干不能为空")
                pq.type, pq.difficulty = edit.type, edit.difficulty
                pq.options, pq.explanation = edit.options, edit.explanation
                try:
                    pq.answer = QuestionCreate(type=edit.type, subject_id=original.subject_id,
                        difficulty=edit.difficulty, content=pq.content, options=edit.options,
                        answer=edit.answer, explanation=edit.explanation).answer
                except ValueError as exc:
                    raise BadRequestError(f"第 {pq.row_index} 行：{exc}") from exc
                error = await asyncio.to_thread(self._image_error, pq)
                if error:
                    raise BadRequestError(f"第 {pq.row_index} 行：{error}")
                reviewed.append(pq)
            all_parsed = reviewed
        else:
            for pq in all_parsed:
                try:
                    pq.answer = QuestionCreate(type=pq.type, subject_id=pq.subject_id,
                        difficulty=pq.difficulty, content=pq.content, options=pq.options,
                        answer=pq.answer, explanation=pq.explanation).answer
                except ValueError as exc:
                    raise BadRequestError(f"第 {pq.row_index} 行题目字段无效，请重新预览复核") from exc

        raw_digest = await asyncio.to_thread(lambda: hashlib.sha256(file_path.read_bytes()).hexdigest())

        # 1. 备份
        backup_note = f"导入前自动备份 - {record_filename}"
        backup_record = await backup_service.create(note=backup_note)

        # 使用 row_N 格式的 token 进行匹配
        # 过滤：只导入 token 在 selected_set 中的题目
        selected_parsed: list[ParsedQuestion] = [
            pq for pq in all_parsed
            if f"row_{pq.row_index}" in selected_set
        ]

        # 附加标签：解析一次，所有导入题目共用
        attached_tags: list[Tag] = []
        async with async_session_factory() as session:
            if session.get_bind().dialect.name == "sqlite":
                # sqlite3 的旧事务模式不会为 SELECT 自动发出 BEGIN；若直接
                # RELEASE 首个 SAVEPOINT，它会提前提交，外层 rollback 无效。
                await session.execute(text("BEGIN"))
            from app.services.image_lifecycle import fence
            await fence(session)
            for target in set(pq.subject_id for pq in selected_parsed):
                _, attached_tags = await resolve_import_targets(session, target, tag_ids)

            candidate_hashes = await asyncio.to_thread(lambda: [self._compute_hash(pq) for pq in selected_parsed])
            candidate_hashes.extend(self._legacy_hash(pq) for pq in selected_parsed)
            candidates = await self._query_duplicate_candidates(session, candidate_hashes)
            image_digest_cache: dict[int, tuple[str, ...] | None] = {}

            total_count = len(selected_parsed) + len(parse_result.errors)
            success_count = 0
            fail_count = len(parse_result.errors)
            duplicates_skipped = 0
            errors: list[dict[str, Any]] = [
                {"row": issue.row, "reason": issue.reason}
                for issue in parse_result.errors
            ]
            created_assets: dict[int, list[str]] = {}
            failed_assets: list[str] = []

            try:
                for pq in selected_parsed:
                    image_error = await asyncio.to_thread(self._image_error, pq)
                    if image_error is not None:
                        fail_count += 1
                        errors.append({"row": pq.row_index, "reason": image_error})
                        continue

                    content_hash = await asyncio.to_thread(self._compute_hash, pq)
                    is_dup = await self._matches_duplicate(
                        pq, content_hash, candidates, image_digest_cache, dedup_scope,
                    )
                    if is_dup and duplicate_policy == 'skip':
                        duplicates_skipped += 1
                        continue

                    question = Question(
                        type=pq.type,
                        subject_id=pq.subject_id,
                        difficulty=pq.difficulty,
                        content=pq.content,
                        options=pq.options,
                        answer=pq.answer,
                        explanation=pq.explanation,
                        images=[],
                        content_hash=content_hash,
                    )
                    attempted_paths: list[str] = []
                    try:
                        # 每题独立保存点：图片或数据库写入失败不污染其他题。
                        async with session.begin_nested():
                            session.add(question)
                            if attached_tags:
                                question.tags = list(attached_tags)
                            await session.flush()
                            question.images = await self._save_images(question, pq, attempted_paths)
                            from app.services.image_lifecycle import register_bound
                            await register_bound(session, question.images)
                            await session.flush()
                    except asyncio.CancelledError:
                        failed_assets.extend(attempted_paths)
                        await self._cleanup_image_paths(attempted_paths, session)
                        raise
                    except Exception as exc:
                        failed_assets.extend(attempted_paths)
                        await self._cleanup_image_paths(attempted_paths, session)
                        logger.warning("导入题目失败: row={} — {}", pq.row_index, exc)
                        fail_count += 1
                        errors.append({"row": pq.row_index, "reason": "题目或图片保存失败"})
                    else:
                        created_assets[question.id] = attempted_paths
                        candidates.setdefault(content_hash, []).append((
                            question.id, self._legacy_hash(pq), question.images, question.subject_id,
                        ))
                        image_digest_cache[question.id] = await asyncio.to_thread(parsed_image_digests, pq)
                        success_count += 1

                # 题目与导入日志同一事务提交，提交前失败可安全补偿文件。
                import_record = ImportRecord(
                    filename=record_filename,
                    format=format,
                    total_count=total_count,
                    success_count=success_count,
                    fail_count=fail_count,
                    backup_path=str(backup_record.path) if backup_record else None,
                    **audit_fields(owner_id=owner_id, source_digest=raw_digest, source_kind="file",
                        backup=backup_record, duplicates=duplicates_skipped, errors=errors),
                )
                session.add(import_record)
                await session.flush()
                import_id = import_record.id
                await session.commit()
                from app.services.image_lifecycle import reap
                try:
                    await reap(async_session_factory,image_service)
                except Exception as exc:
                    logger.warning("导入已提交，图片回收稍后重试: {}", type(exc).__name__)

            except BaseException:
                try:
                    await session.rollback()
                except BaseException as rollback_exc:
                    logger.warning("导入失败后数据库回滚再次失败: {}", rollback_exc)
                await self._cleanup_uncommitted_images(created_assets)
                await self._cleanup_image_paths(failed_assets)
                raise

            return {
                "import_id": import_id,
                "filename": record_filename,
                "format": format,
                "total": total_count,
                "success": success_count,
                "fail": fail_count,
                "duplicates_skipped": duplicates_skipped,
                "backup_id": import_record.backup_id,
                "errors": errors,
            }

    # ----------------------------------------------------------------
    # 辅助方法
    # ----------------------------------------------------------------

    @staticmethod
    def _source_fingerprint(
        file_path: Path, format: str, csv_encoding: str, csv_delimiter: str,
        dedup_scope: str = 'global', duplicate_policy: str = 'skip', subject_id: int | None = None,
    ) -> str:
        """绑定预览文件字节与解析设置，避免确认时误换文件或解释方式。"""
        digest = hashlib.sha256()
        for value in (format.lower(), csv_encoding, csv_delimiter):
            digest.update(value.encode("utf-8"))
            digest.update(b"\0")
        if dedup_scope != 'global' or duplicate_policy != 'skip':
            digest.update(json.dumps([dedup_scope, duplicate_policy,
                (subject_id if subject_id is not None else settings.IMPORT_DEFAULT_SUBJECT_ID)
                if dedup_scope == 'subject' else None], separators=(',', ':')).encode('utf-8'))
            digest.update(b'\0')
        with file_path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @classmethod
    def _parse_file(
        cls, file_path: Path, format: str, csv_encoding: str, csv_delimiter: str,
    ) -> ParseResult:
        parser_cls = cls._get_parser_cls(format)
        try:
            parser = (parser_cls(encoding=csv_encoding, delimiter=csv_delimiter)
                      if parser_cls is CsvParser else parser_cls())
            if hasattr(parser, "parse_with_diagnostics"):
                return parser.parse_with_diagnostics(file_path)
            return ParseResult(questions=parser.parse(file_path))
        except ValueError as exc:
            raise BadRequestError(f"文件解析失败：{exc}") from exc

    @staticmethod
    def _get_parser_cls(format: str) -> type:
        """按格式获取解析器类，旧版格式给出明确提示。"""
        fmt = (format or "").lower()
        if fmt in _LEGACY_FORMATS:
            raise BadRequestError(
                f"不支持旧版 .{fmt} 格式（请用 Office 另存为 .xlsx / .docx 后重新导入）"
            )
        parser_cls = _PARSER_MAP.get(fmt)
        if parser_cls is None:
            raise BadRequestError(f"不支持的格式: {format}，支持: csv, xlsx, json, docx")
        return parser_cls

    @staticmethod
    async def _save_images(
        question: Question, pq: ParsedQuestion, attempted_paths: list[str]
    ) -> list[str]:
        """保存题目图片，返回相对路径列表。"""
        saved: list[str] = []
        for seq, img_data in enumerate(pq.images):
            rel_path = await image_service.save_bytes_tracked(
                img_data, question.id, seq, attempted_paths
            )
            saved.append(rel_path)
        return saved

    @staticmethod
    async def _cleanup_image_paths(paths: list[str], session=None) -> None:
        if not paths:
            return
        from app.services.image_lifecycle import enqueue_paths, enqueue_for_recovery, reap
        if session is not None:
            await enqueue_paths(session, paths)
        else:
            try:
                await enqueue_for_recovery(async_session_factory, paths)
                await reap(async_session_factory,image_service)
            except Exception as exc:
                logger.warning("图片回收队列暂不可用，保留文件等待扫描重试: {}", type(exc).__name__)

    @classmethod
    async def _cleanup_uncommitted_images(cls, created_assets: dict[int, list[str]]) -> None:
        """提交结果不明时，确认题目不存在才清理图片。"""
        if not created_assets:
            return
        try:
            async with async_session_factory() as verify_session:
                result = await verify_session.execute(
                    select(Question.id, Question.images).where(Question.id.in_(created_assets))
                )
                persisted_images = {question_id: set(images or []) for question_id, images in result.all()}
        except Exception as exc:
            # 无法确认提交结果时保留文件，避免误删已提交题目的图片。
            logger.warning("导入提交状态核对失败，保留图片待对账: {}", exc)
            return
        for question_id, paths in created_assets.items():
            unreferenced = [path for path in paths if path not in persisted_images.get(question_id, set())]
            await cls._cleanup_image_paths(unreferenced)

    # ----------------------------------------------------------------
    # 去重
    # ----------------------------------------------------------------

    @staticmethod
    def _compute_hash(pq: ParsedQuestion) -> str:
        """计算包含图片字节摘要的导入指纹；无图保持旧哈希。

        Args:
            pq: 解析后的题目。

        Returns:
            64 位十六进制哈希字符串。
        """
        return fingerprint_question(pq)

    @staticmethod
    def _legacy_hash(pq: ParsedQuestion) -> str:
        try:
            return canonical_base_hash(pq.content, pq.type, pq.options, pq.answer)
        except (ValueError, TypeError):
            return Question.compute_hash(pq.content or "", pq.type, pq.options, pq.answer)

    @staticmethod
    def _preview_images(pq: ParsedQuestion) -> list[str]:
        urls = []
        for data in pq.images:
            try:
                ext = validate_image(data)
                mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
                urls.append(f"data:{mime};base64," + base64.b64encode(data).decode("ascii"))
            except (BadRequestError, PayloadTooLargeError):
                # Keep indices stable even for corrupt assets; confirmation rejects them.
                urls.append("")
        return urls

    @staticmethod
    def _image_error(pq: ParsedQuestion) -> str | None:
        for index, data in enumerate(pq.images):
            try:
                validate_image(data)
            except (BadRequestError, PayloadTooLargeError) as exc:
                return f"第 {index + 1} 张图片无效：{exc.detail}"
        try:
            validate_image_references([(f"字段 {i + 1}", value) for i, value in enumerate(question_image_texts(vars(pq)))], len(pq.images))
        except ValidationError as exc:
            return f"图片占位符缺少对应图片或格式错误：{exc.detail}"
        return None

    @staticmethod
    async def _load_duplicate_candidates(
        hashes: list[str],
    ) -> dict[str, list[tuple[int, str, list[str] | None]]]:
        """预览阶段批量加载新旧哈希候选，避免逐题建 session。"""
        async with async_session_factory() as session:
            return await ImportService._query_duplicate_candidates(session, hashes)

    @staticmethod
    async def _query_duplicate_candidates(
        session: AsyncSession, hashes: list[str],
    ) -> dict[str, list[tuple[int, str, list[str] | None]]]:
        if not hashes:
            return {}
        unique_hashes = list(set(hashes))
        candidates: dict[str, list[tuple[int, str, list[str] | None]]] = {}
        for start in range(0, len(unique_hashes), 500):
            result = await session.execute(
                select(
                    Question.id, Question.content_hash, Question.content,
                    Question.type, Question.options, Question.answer, Question.images, Question.subject_id,
                ).where(
                    Question.content_hash.in_(unique_hashes[start:start + 500]), Question.answer_status == 'confirmed'
                )
            )
            for question_id, stored_hash, content, qtype, options, answer, paths, subject in result.all():
                try: actual_base = canonical_base_hash(content, qtype, options, answer)
                except (ValueError, TypeError): continue
                candidates.setdefault(stored_hash, []).append((question_id, actual_base, paths, subject))
        return candidates

    @staticmethod
    async def _matches_duplicate(
        pq: ParsedQuestion,
        content_hash: str,
        candidates: dict[str, list[tuple[int, str, list[str] | None]]],
        image_digest_cache: dict[int, tuple[str, ...] | None],
        dedup_scope: str = 'global',
    ) -> bool:
        """Never accept a text-only legacy hash as proof for an image question."""
        legacy_hash = ImportService._legacy_hash(pq)
        try: canonical_base_hash(pq.content, pq.type, pq.options, pq.answer)
        except (ValueError, TypeError): return False
        source_digests = await asyncio.to_thread(parsed_image_digests, pq)
        for candidate_hash in {content_hash, legacy_hash}:
            for question_id, actual_base, paths, subject in candidates.get(candidate_hash, []):
                if dedup_scope == 'subject' and subject != pq.subject_id: continue
                if actual_base != legacy_hash:
                    continue
                if not source_digests:
                    if not paths:
                        return True
                    continue
                if not paths or len(paths) != len(source_digests):
                    continue
                if question_id not in image_digest_cache:
                    image_digest_cache[question_id] = await asyncio.to_thread(
                        persisted_image_digests, paths, image_service._upload_root,
                    )
                if image_digest_cache[question_id] == source_digests:
                    return True
        return False

    # ----------------------------------------------------------------
    # 历史记录
    # ----------------------------------------------------------------

    async def get_history(self) -> list[ImportRecord]:
        """获取导入历史记录。"""
        async with async_session_factory() as session:
            result = await session.execute(
                select(ImportRecord).order_by(ImportRecord.created_at.desc(), ImportRecord.id.desc()).limit(50)
            )
            return list(result.scalars().all())

    async def get_history_by_id(self, import_id: int) -> ImportRecord | None:
        """获取单条导入记录。"""
        async with async_session_factory() as session:
            result = await session.execute(
                select(ImportRecord).where(ImportRecord.id == import_id)
            )
            return result.scalar_one_or_none()


# 全局单例
import_service = ImportService()
