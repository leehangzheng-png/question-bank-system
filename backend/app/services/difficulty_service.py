"""难度判档编排：调模型拿维度分，落判档表并回写 questions.difficulty。

调用侧只关心三件事：给一批题 → 得到每题的 Decision → 写库。模型输出一旦不合契约
（越界、漏题、重复 id）就整批报错，不做"猜一个分数"的兜底：判档表的每一行都要能回答
"这个星是怎么来的"。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone

from loguru import logger

from sqlalchemy import JSON, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.difficulty_assessment import DifficultyAssessment
from app.models.question import Question
from app.services.difficulty_rubric import (
    METHOD, Assessment, Decision, RubricError, build_prompt, decide, parse_items,
)
from app.services.llm_client import LLMClient, LLMError
from app.services.maintenance_service import MaintenanceRejected, maintenance_coordinator

SYSTEM_PROMPT = '你是资深数学教研员，严格按给定规范打分，只输出 JSON，不解释。'
MAX_BATCH = 12


def question_payload(question: Question) -> dict:
    """模型真正看到的字段。没进这里的字段，改了也不该影响判档结论。"""
    return {
        'id': question.id,
        'type': question.type,
        'content': question.content or '',
        'options': question.options_list if hasattr(question, 'options_list') else question.options,
        'answer': question.answer,
        'explanation': question.explanation,
    }


def source_hash(question: Question) -> str:
    """判档依据的输入指纹：模型输入的任一项变了，旧判档就该重算。

    以前这里不含 explanation、且用 `answer_review_original or answer`：只改解析、
    或"改过答案但保留 review_original"这两种编辑都能让旧结论蒙混过关。
    """
    payload = question_payload(question)
    payload.pop('id', None)
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')
                          ).hexdigest()


@dataclass(frozen=True)
class InputSnapshot:
    """判档输入快照：模型实际收到的字段 + 判档前的星级。

    judge_one 要等模型（最长 180s），期间题面可能被编辑、星级可能被人工改过。
    `values` 用来构造回写时的 WHERE 条件，让"核验"和"写入"是同一条 UPDATE。
    """
    hash: str
    difficulty: int
    values: dict


def input_snapshot(question: Question) -> InputSnapshot:
    """指纹用模型视角（payload），条件用存储原文（列值），两者都不是 ORM 派生值。"""
    values = {
        'type': question.type,
        'content': question.content,
        'options': question.options,     # 存库的 JSON 原文；列表形态只给模型看
        'answer': question.answer,
        'explanation': question.explanation,
    }
    return InputSnapshot(hash=source_hash(question), difficulty=question.difficulty, values=values)


def _same_value(column, value):
    """按列的存储形态比较一个值。

    `options`/`answer` 是 JSON 列：库里存的是 `null`/`"2"` 这样的 JSON 文本，
    直接写 `IS NULL` 或 `= '2'` 永远匹配不到（这两个坑各踩过一次）。JSON 列因此
    用同一类型的 bind 让驱动按原格式序列化后再比较。
    """
    if isinstance(column.type, JSON):
        return column == literal(value, type_=column.type)
    return column.is_(None) if value is None else column == value


def _guard_conditions(snapshot: InputSnapshot) -> list:
    """回写条件的唯一来源：模型输入字段 + 判档前星级，任一被改过就匹配不到行。"""
    conditions = [
        _same_value(column, snapshot.values[name])
        for name, column in (
            ('type', Question.type),
            ('content', Question.content),
            ('options', Question.options),
            ('answer', Question.answer),
            ('explanation', Question.explanation),
        )
    ]
    conditions.append(Question.difficulty == snapshot.difficulty)
    return conditions


async def judge_group(client, questions: list[Question]) -> list[Assessment]:
    """一批题一次调用；返回的 Assessment 顺序不保证与输入一致，按 qid 取用。"""
    if not questions:
        return []
    if len(questions) > MAX_BATCH:
        raise RubricError(f'单次最多判 {MAX_BATCH} 题，收到 {len(questions)}')
    payload = [question_payload(question) for question in questions]
    reply = await client.chat(build_prompt(payload), system_prompt=SYSTEM_PROMPT,
                              temperature=0.0, max_tokens=4096, timeout=180.0)
    return parse_items(reply, {item['id'] for item in payload})


async def save(db: AsyncSession, question: Question, assessment: Assessment,
               *, model: str | None = None,
               expect: InputSnapshot | None = None) -> Decision | None:
    """写判档表并回写星级；被模型判定为"残缺不可判"的题只落 skip 原因，不动星级。

    `expect` 给定时，星级回写是一条带条件的 UPDATE（WHERE 里带上模型输入字段与
    判档前星级）：核验与写入不可分割，中间插不进人工编辑；匹配不到行就丢弃结论，
    连判档行也不写。批处理工具与测试复用 `save` 时可以不传，走普通的赋值路径。
    """
    if assessment.skip_reason:
        row = await _row(db, question.id)
        if row is None:
            row = DifficultyAssessment(question_id=question.id, method=METHOD,
                                       old_difficulty=expect.difficulty if expect else question.difficulty,
                                       created_at=datetime.now(timezone.utc).replace(tzinfo=None))
            db.add(row)
        row.skipped = assessment.skip_reason
        row.source_hash = expect.hash if expect else source_hash(question)
        row.model = model
        row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        await db.flush()
        return None

    decision = decide(assessment)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if expect is not None:
        written = await db.execute(
            update(Question)
            .where(Question.id == question.id, *_guard_conditions(expect))
            .values(difficulty=decision.stars))
        if written.rowcount != 1:
            logger.warning('判档结论已过期（题目在判档期间被改动），丢弃 question={}', question.id)
            return None
        await db.refresh(question)      # 让调用方看到新星级，判档行也按当前值写
    row = await _row(db, question.id)
    if row is None:
        row = DifficultyAssessment(question_id=question.id, method=METHOD,
                                   old_difficulty=expect.difficulty if expect else question.difficulty,
                                   created_at=now)
        db.add(row)
    elif row.old_difficulty is None:
        row.old_difficulty = expect.difficulty if expect else question.difficulty
    row.method = METHOD
    row.b, row.c, row.d, row.e = assessment.b, assessment.c, assessment.d, assessment.e
    row.total = decision.total
    row.knowledge_points = assessment.knowledge_points
    row.k_floor = decision.k_floor or None
    row.level = decision.level
    row.stars = decision.stars
    row.basis = decision.basis
    row.skipped = None
    row.source_hash = expect.hash if expect else source_hash(question)
    row.model = model
    row.updated_at = now
    if expect is None:
        question.difficulty = decision.stars
    await db.flush()
    return decision


async def _row(db: AsyncSession, question_id: int) -> DifficultyAssessment | None:
    return (await db.execute(select(DifficultyAssessment).where(
        DifficultyAssessment.question_id == question_id))).scalar_one_or_none()


# ---------------------------------------------------------------- 单题自动判档

AUTO_DELAY = 0.3          # 等业务事务提交的时间
_AUTO_TASKS: set[asyncio.Task] = set()


async def judge_one(question_id: int, *, model: str | None = None,
                    session: AsyncSession | None = None) -> Decision | None:
    """判一道题并落库；题目还不存在时抛 LookupError（调用方决定是否重试）。

    `session` 只在测试里传（复用夹具事务，避免另开连接看不到未提交的行）；
    生产路径总是自己开事务并提交。
    """
    from app.database import async_session_factory

    if session is None and maintenance_coordinator.is_maintenance:
        return None
    client = LLMClient()
    if session is not None:
        question = await session.get(Question, question_id)
        if question is None:
            raise LookupError(question_id)
        assessments = await judge_group(client, [question])
        return await save(session, question, assessments[0], model=model)
    async with async_session_factory() as db:
        question = await db.get(Question, question_id)
        if question is None:
            raise LookupError(question_id)
        snapshot = input_snapshot(question)
        assessments = await judge_group(client, [question])
        if maintenance_coordinator.is_maintenance:
            return None
        # Only the short write+commit holds the background scope; the model call
        # above must never block a backup/restore drain.
        try:
            async with maintenance_coordinator.background_scope("difficulty-judge"):
                # 回写自带条件（见 save）：题目在判档期间被改动/删除时这里的结论会被丢弃。
                decision = await save(db, question, assessments[0], model=model, expect=snapshot)
                await db.commit()
        except MaintenanceRejected:
            return None
        return decision


async def _auto_judge(question_id: int) -> None:
    """新题入库后的后台判档：不阻塞保存，失败也绝不改星级、只记日志。"""
    for attempt in range(5):
        await asyncio.sleep(AUTO_DELAY if attempt == 0 else 0.5)
        try:
            decision = await judge_one(question_id)
        except LookupError:
            continue          # 业务事务还没提交，稍后再试
        except (RubricError, LLMError) as exc:
            logger.warning('自动判档失败 question={} error={}: {}', question_id,
                           type(exc).__name__, exc)
            return
        except Exception as exc:                      # noqa: BLE001 - 后台任务不能炸
            logger.warning('自动判档异常 question={} error={}: {}', question_id,
                           type(exc).__name__, exc)
            return
        if decision is None:
            logger.info('自动判档未回写星级 question={}（题目已变更或判定为不可判）', question_id)
            return
        logger.info('自动判档完成 question={} level={} stars={}',
                    question_id, getattr(decision, 'level', None),
                    getattr(decision, 'stars', None))
        return
    logger.warning('自动判档放弃 question={}：题目在等待期内仍未可见', question_id)


def schedule(question_id: int) -> None:
    """题目保存后调用：开启一个不等待的后台判档任务（可在配置里关掉）。"""
    from app.config import settings
    if not settings.DIFFICULTY_AUTO_JUDGE:
        return
    task = asyncio.create_task(_auto_judge(question_id))
    _AUTO_TASKS.add(task)
    task.add_done_callback(_AUTO_TASKS.discard)
