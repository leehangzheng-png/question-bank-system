"""练习服务 — 抽题、判题、错题管理、统计。"""

from __future__ import annotations

import json
import random
import hashlib
from functools import wraps
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, func, and_, false, Float, update
from sqlalchemy.exc import OperationalError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.practice import PracticeSession, PracticeAnswer
from app.exceptions import BadRequestError, NotFoundError, ConflictError, ServiceUnavailableError
from app.database_errors import is_database_busy
from app.models.favorite import FavoriteFolder, FavoriteItem
from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from app.models.wrong_book import WrongBookItem
from app.repositories.wrong_book_repo import wrong_book_repo
from app.schemas.practice import StartPracticeRequest, SubmitAnswerRequest, PracticeGradeSnapshot
from app.services.answer_format import answer_status_for_value


def practice_database_errors(method):
    @wraps(method)
    async def call(*args, **kwargs):
        try:
            return await method(*args, **kwargs)
        except OperationalError as exc:
            if is_database_busy(exc):
                raise ServiceUnavailableError('练习正在处理，请稍后使用原提交重试') from exc
            raise
        except IntegrityError as exc:
            raise ConflictError('练习记录已变化，请重新加载后重试') from exc
    return call


class PracticeService:
    """练习服务。

    模式:
      - random: 随机抽题
      - sequential: 顺序刷题
      - wrong_book: 错题重做
    """

    # ----------------------------------------------------------------
    # 开始会话
    # ----------------------------------------------------------------

    async def start_session(
        self,
        db: AsyncSession,
        user_id: int,
        mode: str = "random",
        filters: dict | None = None,
    ) -> PracticeSession:
        """创建练习会话。

        Args:
            db: 数据库会话。
            user_id: 用户 ID。
            mode: 模式（random / sequential / wrong_book）。
            filters: 筛选条件 {subject_id, type, difficulty, tag_ids, count}。

        Returns:
            新创建的 PracticeSession。
        """
        try:
            request = StartPracticeRequest.model_validate({'mode': mode, 'filters': filters})
        except ValidationError as exc:
            raise BadRequestError('练习模式或筛选条件无效') from exc
        mode = request.mode
        filters = request.filters.model_dump() if request.filters is not None else {}
        await self._validate_chapters(db, filters)
        count = filters.get('count', 20)

        if mode == "wrong_book":
            question_ids = await self._get_wrong_question_ids(db, user_id, filters)
            if not question_ids:
                raise BadRequestError("错题本为空或没有符合筛选条件且答案已确认的题目")
        else:
            question_ids = await self._query_question_ids(db, filters, user_id)

        if not question_ids:
            raise BadRequestError("没有符合条件且答案已确认的题目，请先补全未知答案")

        # 随机模式：打乱顺序。用系统随机源而不是全局 random：这个顺序会决定用户先做
        # 哪几道题，可预测的伪随机没有必要保留（成本只是一次 shuffle）。
        if mode == "random":
            random.SystemRandom().shuffle(question_ids)

        # 限制数量
        question_ids = question_ids[:min(count, len(question_ids))]
        if not question_ids:
            raise BadRequestError('没有可练习的题目')

        session = PracticeSession(
            user_id=user_id,
            mode=mode,
            filters=filters,
            total_questions=len(question_ids),
        )
        db.add(session)
        await db.flush()

        # 存储题目顺序（通过 answer 记录隐式管理，首次查询时按 questions 列表顺序返回）
        # 将 question_ids_order 存在 filters 中作为内部字段
        session.filters = (filters or {}) | {"_qids": question_ids}
        await db.flush()
        await db.refresh(session)

        return session

    # ----------------------------------------------------------------
    # 获取下一题
    # ----------------------------------------------------------------

    @practice_database_errors
    async def get_next_question(
        self,
        db: AsyncSession,
        session: PracticeSession,
    ) -> dict | None:
        """获取下一道待答题目。

        Args:
            db: 数据库会话。
            session: 当前练习会话。

        Returns:
            题目数据字典，如果已完成则返回 None。
        """
        session = await self._lock_session(db, session)
        # 获取已答题目 ID
        answered_qids, correct_count, record_count = await self._get_answered_progress(db, session.id)

        # Recheck historical sessions and edits made after a session started.
        # Unavailable unanswered items are skipped, never recorded as mistakes.
        qids = self._session_question_ids(session, answered_qids, correct_count, record_count)
        if session.is_completed:
            return None
        stmt = (
            select(Question)
            .options(selectinload(Question.subject), selectinload(Question.tags))
            .where(Question.id.in_([qid for qid in qids if qid not in answered_qids]))
            .order_by(Question.id).with_for_update()
            .execution_options(populate_existing=True)
        )
        questions = {q.id: q for q in (await db.execute(stmt)).scalars().all()}
        eligible = {qid for qid, q in questions.items() if q.has_confirmed_answer}
        kept = [qid for qid in qids if qid in answered_qids or qid in eligible]
        skipped = list(dict.fromkeys([*(session.filters or {}).get('_skipped_qids', []),
            *(qid for qid in qids if qid not in kept)]))
        if kept != qids:
            session.filters = (session.filters or {}) | {'_qids': kept, '_skipped_qids': skipped}
        session.total_questions = len(kept)
        next_qid = next((qid for qid in kept if qid not in answered_qids), None)
        if next_qid is None:
            session.is_completed = True
            session.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        await db.flush()
        return self._question_to_dict(questions[next_qid]) if next_qid is not None else None

    # ----------------------------------------------------------------
    # 提交答案
    # ----------------------------------------------------------------

    @practice_database_errors
    async def submit_answer(
        self,
        db: AsyncSession,
        session: PracticeSession,
        question_id: int,
        user_answer: Any,
        time_spent_ms: int = 0,
        submission_id=None,
    ) -> dict:
        """提交答案并返回判定结果。

        Args:
            db: 数据库会话。
            session: 当前练习会话。
            question_id: 题目 ID。
            user_answer: 用户答案。
            time_spent_ms: 答题耗时（毫秒）。

        Returns:
            {is_correct, correct_answer, explanation, session_progress}。
        """
        try:
            request = SubmitAnswerRequest.model_validate({'question_id': question_id,
                'answer': user_answer, 'time_spent_ms': time_spent_ms, 'submission_id': submission_id})
        except ValidationError as exc:
            raise BadRequestError('题目编号或答题耗时无效') from exc
        try:
            encoded_answer = json.dumps(user_answer, ensure_ascii=False, allow_nan=False)
            fingerprint = hashlib.sha256(json.dumps({'question_id': question_id,
                'answer': user_answer, 'time_spent_ms': time_spent_ms}, ensure_ascii=False,
                sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        except (ValueError, TypeError) as exc:
            raise BadRequestError('答案不是有效的 JSON 值') from exc
        token = request.submission_id.hex if request.submission_id is not None else None
        session = await self._lock_session(db, session)
        answered_qids, correct_count, record_count = await self._get_answered_progress(db, session.id)
        qids = self._session_question_ids(session, answered_qids, correct_count, record_count)
        if token is not None:
            previous = (await db.execute(select(PracticeAnswer).where(
                PracticeAnswer.session_id == session.id, PracticeAnswer.submission_id == token)
                .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
            if previous is not None:
                if previous.submission_hash != fingerprint or previous.question_id != question_id:
                    raise ConflictError('该提交标识已用于其他答案，请重新加载练习')
                try:
                    snapshot = PracticeGradeSnapshot.model_validate(previous.result_snapshot)
                except ValidationError as exc:
                    raise BadRequestError('历史提交结果不完整，请重新加载练习') from exc
                if snapshot.is_correct != previous.is_correct or json.dumps(snapshot.user_answer,
                        sort_keys=True, allow_nan=False) != json.dumps(user_answer, sort_keys=True, allow_nan=False):
                    raise BadRequestError('历史提交结果与作答记录不一致，请重新加载练习')
                return {**snapshot.model_dump(), 'session': self._session_progress(session)}
        if session.is_completed:
            raise BadRequestError("该练习会话已完成")
        # 检查是否已答过
        if question_id in answered_qids:
            raise BadRequestError("本题已作答")

        # 校验题目属于本会话，防止任意 question_id 污染会话进度/错题本
        if question_id not in qids:
            raise BadRequestError("该题目不属于当前练习会话")

        # 查询题目正确答案
        stmt = select(Question).where(Question.id == question_id).with_for_update().execution_options(populate_existing=True)
        result = await db.execute(stmt)
        question = result.scalar_one_or_none()
        if not question:
            raise NotFoundError(f"题目 {question_id} 不存在")
        if not question.has_confirmed_answer:
            raise BadRequestError("该题答案未知或待修复，不能判分；请重新加载下一题")

        # 判定正误（传入选项，用于兼容选项全文形式的旧答案）
        reference_answer = question.confirmed_answer
        is_correct = self._check_answer(question.type, reference_answer, user_answer, question.options_list)

        # 记录作答
        answer_record = PracticeAnswer(
            session_id=session.id,
            question_id=question_id,
            user_answer=encoded_answer,
            submission_id=token,
            submission_hash=fingerprint if token is not None else None,
            is_correct=is_correct,
            time_spent_ms=time_spent_ms,
        )
        snapshot = {
            'is_correct': is_correct, 'correct_answer': reference_answer,
            'user_answer': user_answer, 'explanation': question.explanation or '',
            'images': question.images or [],
        }
        answer_record.result_snapshot = snapshot if token is not None else None
        db.add(answer_record)

        # 更新会话进度
        session.answered_count += 1
        if is_correct:
            session.correct_count += 1

        # 检查是否完成
        if session.answered_count >= len(qids):
            session.is_completed = True
            session.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)

        await db.flush()

        return {**snapshot, 'session': self._session_progress(session)}

    async def _validate_chapters(self, db: AsyncSession, filters: dict) -> None:
        """Require chapter ids to be leaf subjects inside the selected subject."""
        chapter_ids = filters.get('chapter_ids') or []
        if not chapter_ids:
            return
        subject_id = filters.get('subject_id')
        if subject_id is None:
            raise BadRequestError('选择章节前请先选择科目')
        rows = (await db.execute(select(Subject.id, Subject.parent_id))).all()
        parents = {row.id: row.parent_id for row in rows}
        if subject_id not in parents:
            raise BadRequestError('所选科目不存在')
        children: dict[int, list[int]] = {}
        for child, parent in parents.items():
            if parent is not None:
                children.setdefault(parent, []).append(child)
        descendants: set[int] = set()
        stack = [subject_id]
        while stack:
            current = stack.pop()
            if current in descendants:
                continue
            descendants.add(current)
            stack.extend(children.get(current, ()))
        leaves = {item_id for item_id in parents if item_id not in children}
        normalized = sorted(set(chapter_ids))
        if any(item_id not in descendants or item_id not in leaves for item_id in normalized):
            raise BadRequestError('章节必须属于所选科目且为末级章节')
        filters['chapter_ids'] = normalized

    @practice_database_errors
    async def finish_session(
        self,
        db: AsyncSession,
        session: PracticeSession,
    ) -> dict:
        """End a practice session early and settle only the recorded answers.

        Unanswered questions stay unanswered; accuracy is correct / answered,
        matching the product decision for early termination. Repeating the call
        is idempotent and never rewrites an existing completion time.
        """
        session = await self._lock_session(db, session)
        answered, correct, record_count = await self._get_answered_progress(db, session.id)
        self._session_question_ids(session, answered, correct, record_count)
        if not session.is_completed:
            session.is_completed = True
            session.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
            await db.flush()
        elif session.completed_at is None:
            session.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
            await db.flush()
        return self._session_progress(session)

    @staticmethod
    def _session_progress(session):
        return {
            "answered_count": session.answered_count,
            "correct_count": session.correct_count,
            "total_questions": session.total_questions,
            "accuracy": session.accuracy,
            "is_completed": session.is_completed,
            "skipped_count": len((session.filters or {}).get('_skipped_qids', [])),
        }

    # ----------------------------------------------------------------
    # 统计
    # ----------------------------------------------------------------

    async def get_user_stats(self, db: AsyncSession, user_id: int) -> dict:
        """获取用户练习统计。

        Args:
            db: 数据库会话。
            user_id: 用户 ID。

        Returns:
            统计数据字典。
        """
        # 总会话数
        stmt = select(func.count(PracticeSession.id)).where(
            PracticeSession.user_id == user_id
        )
        result = await db.execute(stmt)
        total_sessions = result.scalar() or 0

        # 总答题数
        stmt2 = (
            select(func.count(PracticeAnswer.id))
            .join(PracticeSession, PracticeAnswer.session_id == PracticeSession.id)
            .where(PracticeSession.user_id == user_id)
        )
        result2 = await db.execute(stmt2)
        total_answers = result2.scalar() or 0

        # 总正确数
        stmt3 = (
            select(func.count(PracticeAnswer.id))
            .join(PracticeSession, PracticeAnswer.session_id == PracticeSession.id)
            .where(
                and_(
                    PracticeSession.user_id == user_id,
                    PracticeAnswer.is_correct == True,  # noqa: E712
                )
            )
        )
        result3 = await db.execute(stmt3)
        total_correct = result3.scalar() or 0

        # 平均正确率
        stmt4 = select(
            func.avg(
                func.cast(PracticeSession.correct_count, Float) /
                func.cast(func.nullif(PracticeSession.answered_count, 0), Float)
            )
        ).where(
            and_(
                PracticeSession.user_id == user_id,
                PracticeSession.answered_count > 0,
            )
        )
        result4 = await db.execute(stmt4)
        avg_acc = result4.scalar()
        avg_accuracy = round((avg_acc or 0) * 100, 1)

        # 错题数
        wrong_count = await wrong_book_repo.count_for_user(db, user_id)

        # 最近练习时间
        stmt5 = (
            select(func.max(PracticeSession.started_at))
            .where(PracticeSession.user_id == user_id)
        )
        result5 = await db.execute(stmt5)
        last_practice = result5.scalar()

        return {
            "total_sessions": total_sessions,
            "total_answers": total_answers,
            "total_correct": total_correct,
            "overall_accuracy": round(total_correct / total_answers * 100, 1) if total_answers else 0,
            "avg_session_accuracy": avg_accuracy,
            "wrong_count": wrong_count,
            "last_practice_at": last_practice.isoformat() if last_practice else None,
        }

    # ----------------------------------------------------------------
    # 会话列表
    # ----------------------------------------------------------------

    async def list_sessions(
        self,
        db: AsyncSession,
        user_id: int,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[PracticeSession], int]:
        """获取用户的练习会话列表（分页）。"""
        stmt = (
            select(PracticeSession)
            .where(PracticeSession.user_id == user_id)
            .order_by(PracticeSession.started_at.desc(), PracticeSession.id.desc())
        )
        # 总数
        count_stmt = select(func.count()).select_from(stmt.subquery())
        result = await db.execute(count_stmt)
        total = result.scalar() or 0

        # 分页
        offset = (page - 1) * page_size
        stmt2 = stmt.offset(offset).limit(page_size)
        result2 = await db.execute(stmt2)
        sessions = result2.scalars().all()

        return list(sessions), total

    async def get_session(self, db: AsyncSession, session_id: int) -> PracticeSession | None:
        """获取单个会话详情。"""
        stmt = (
            select(PracticeSession)
            .options(selectinload(PracticeSession.answers))
            .where(PracticeSession.id == session_id)
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    # ----------------------------------------------------------------
    # 内部方法
    # ----------------------------------------------------------------

    @practice_database_errors
    async def validate_session(self, db: AsyncSession, session: PracticeSession) -> None:
        """Validate a loaded session after its owner's authorization check."""
        session = await self._lock_session(db, session)
        progress = await self._get_answered_progress(db, session.id)
        self._session_question_ids(session, *progress)

    async def _lock_session(self, db, session):
        """Database-held fence, lasting to caller commit/rollback across workers.

        UPDATE takes SQLite's writer lock and MySQL's row lock. Current reads
        refresh ORM state and bypass MySQL repeatable-read snapshots.
        """
        result = await db.execute(update(PracticeSession).where(
            PracticeSession.id == session.id, PracticeSession.user_id == session.user_id)
            .values(answered_count=PracticeSession.answered_count)
            .execution_options(synchronize_session=False))
        if result.rowcount != 1:
            raise NotFoundError('练习会话不存在')
        return (await db.execute(select(PracticeSession).where(PracticeSession.id == session.id)
            .with_for_update().execution_options(populate_existing=True))).scalar_one()

    @staticmethod
    def _session_question_ids(session: PracticeSession, answered: set[int],
                              correct_count: int, record_count: int) -> list[int]:
        """Fail closed on malformed membership or inconsistent unfinished progress.

        Do not infer membership from a submitted question, or rewrite old answers.
        An explicitly empty, unanswered legacy list can be completed by /next.
        """
        filters = session.filters
        qids = filters.get('_qids') if isinstance(filters, dict) else None
        skipped = filters.get('_skipped_qids', []) if isinstance(filters, dict) else None
        def valid_ids(ids):
            return (isinstance(ids, list)
                and all(type(qid) is int and 0 < qid <= 9223372036854775807 for qid in ids)
                and len(ids) == len(set(ids)))
        if (session.mode not in ('random', 'sequential', 'wrong_book')
                or not valid_ids(qids) or not valid_ids(skipped)
                or set(qids) & set(skipped)
                or any(type(value) is not int for value in
                    (session.total_questions, session.answered_count, session.correct_count))
                or not 0 <= session.correct_count <= session.answered_count <= session.total_questions
                or session.total_questions != len(qids)
                or record_count != len(answered) or record_count != session.answered_count
                or correct_count != session.correct_count or not answered.issubset(qids)):
            # Early finish is supported: a completed session may leave some qids unanswered.
            # The membership/counter consistency checks above still fail closed.
            raise BadRequestError('练习会话题单或进度异常，请重新开始练习')
        return qids

    @staticmethod
    async def _subject_scope(db: AsyncSession, filters: dict | None) -> list[int] | None:
        """把筛选条件里的科目展开成子树；没有科目条件时返回 None（不筛）。"""
        if not filters or filters.get('subject_id') is None:
            return None
        from app.services.subject_service import subtree_ids

        return await subtree_ids(db, filters['subject_id'])

    @staticmethod
    def _apply_filters(stmt, filters: dict | None, *, subject_scope: list[int] | None = None,
                       favorite_user_id: int | None = None):
        if filters:
            if filters.get('subject_id') is not None:
                # 与列表/导出同一判据：科目按子树筛。subject_scope 由调用方从库里算，
                # 不写进会话的 filters（那是持久化状态，树变了它就该跟着变）。
                stmt = stmt.where(Question.subject_id.in_(subject_scope or [filters['subject_id']]))
            if filters.get('chapter_ids'):
                stmt = stmt.where(Question.subject_id.in_(filters['chapter_ids']))
            if filters.get('type') is not None:
                stmt = stmt.where(Question.type == filters['type'])
            if filters.get('difficulty') is not None:
                stmt = stmt.where(Question.difficulty == filters['difficulty'])
            if filters.get('tag_ids'):
                stmt = stmt.where(Question.tags.any(Tag.id.in_(filters['tag_ids'])))
            if filters.get('favorite_folder_ids'):
                if favorite_user_id is None:
                    stmt = stmt.where(false())
                else:
                    stmt = stmt.where(Question.id.in_(
                        select(FavoriteItem.question_id)
                        .join(FavoriteFolder, FavoriteFolder.id == FavoriteItem.folder_id)
                        .where(FavoriteFolder.user_id == favorite_user_id,
                               FavoriteFolder.id.in_(filters['favorite_folder_ids']))))
        return stmt

    async def _query_question_ids(
        self, db: AsyncSession, filters: dict | None, user_id: int
    ) -> list[int]:
        """根据筛选条件查询题目 ID 列表（收藏夹筛选只认当前用户）。"""
        stmt = select(Question.id, Question.type, Question.answer, Question.options).where(
            Question.answer_status == 'confirmed')

        stmt = self._apply_filters(stmt, filters, subject_scope=await self._subject_scope(db, filters),
                                   favorite_user_id=user_id)

        stmt = stmt.order_by(Question.id)
        result = await db.execute(stmt)
        return [row.id for row in result.all()
            if answer_status_for_value(row.answer, row.type, row.options) == 'confirmed']

    async def _get_wrong_question_ids(
        self, db: AsyncSession, user_id: int, filters: dict | None = None
    ) -> list[int]:
        """获取用户所有错题的题目 ID（去重）。"""
        stmt = (
            select(Question.id, Question.type, Question.answer, Question.options)
            .join(WrongBookItem, WrongBookItem.question_id == Question.id)
            .where(
                and_(
                    WrongBookItem.user_id == user_id,
                    Question.answer_status == 'confirmed',
                )
            )
            .order_by(Question.id)
        )
        result = await db.execute(self._apply_filters(
            stmt, filters, subject_scope=await self._subject_scope(db, filters),
            favorite_user_id=user_id))
        return [row.id for row in result.all()
            if answer_status_for_value(row.answer, row.type, row.options) == 'confirmed']

    async def _get_answered_progress(
        self, db: AsyncSession, session_id: int
    ) -> tuple[set[int], int, int]:
        """Read authoritative records together, including duplicate/correct totals."""
        stmt = select(PracticeAnswer.question_id, PracticeAnswer.is_correct).where(
            PracticeAnswer.session_id == session_id
        ).with_for_update()
        result = await db.execute(stmt)
        rows = result.all()
        return {row.question_id for row in rows}, sum(row.is_correct for row in rows), len(rows)

    @staticmethod
    def _check_answer(qtype: int, correct: Any, user: Any, options: list[str] | None = None) -> bool:
        """判定答案正误（宽容匹配，规则见 answer_format.judge_answer）。"""
        from app.services.answer_format import judge_answer
        return judge_answer(qtype, correct, user, options)

    @staticmethod
    def _question_to_dict(question: Question, include_answer: bool = False) -> dict:
        """将 Question ORM 对象转为字典。

        Args:
            question: Question ORM 对象。
            include_answer: 是否包含正确答案与解析。
                答题过程中不下发答案（防止作弊），
                仅在判分结果或错题回顾中返回。
        """
        tags = [tag.name for tag in question.tags] if question.tags else []
        data = {
            "id": question.id,
            "type": question.type,
            "difficulty": question.difficulty,
            "content": question.content or "",
            "options": question.options if isinstance(question.options, list) else (question.options or None),
            "subject_name": question.subject.name if question.subject else "",
            "tags": tags,
            "images": question.images if isinstance(question.images, list) else (question.images or []),
        }
        if include_answer:
            data["answer"] = question.confirmed_answer
            data["explanation"] = question.explanation or ""
        from app.services.question_image_fields import question_image_texts
        import re
        fields = {'content': question.content, 'options': question.options,
                  'answer': question.answer, 'explanation': question.explanation}
        data['has_image_references'] = any(re.search(r'\{\{img:\d+\}\}', text)
                                           for text in question_image_texts(fields))
        if not include_answer and data['has_image_references']:
            visible = '\n'.join([question.content or '', *(question.options or [])])
            indices = set(re.findall(r'\{\{img:(\d+)\}\}', visible))
            data['images'] = [path if str(index) in indices else '' for index, path in enumerate(data['images'])]
        return data


# 全局单例
practice_service = PracticeService()
