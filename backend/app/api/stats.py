"""统计面板 API — 各维度聚合统计数据。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.question import Question
from app.models.subject import Subject
from app.models.question_tag import QuestionTag
from app.models.tag import Tag
from app.models.import_record import ImportRecord
from app.schemas.common import ApiResponse
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)

TYPE_NAMES: dict[int, str] = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题", 5: "简答题"}
DIFFICULTY_NAMES: dict[int, str] = {1: "容易", 2: "较易", 3: "中等", 4: "较难", 5: "困难"}


@router.get("/overview", response_model=ApiResponse)
async def get_overview(db: AsyncSession = Depends(get_db)):
    """获取概览统计。

    Returns:
        {
            "total_questions": int,
            "total_subjects": int,
            "total_tags": int,
            "last_import_time": str | None,
        }
    """
    # 题目总数
    q_result = await db.execute(select(func.count(Question.id)))
    total_questions = q_result.scalar() or 0

    # 科目总数
    s_result = await db.execute(select(func.count(Subject.id)))
    total_subjects = s_result.scalar() or 0

    # 标签总数
    t_result = await db.execute(select(func.count(Tag.id)))
    total_tags = t_result.scalar() or 0

    # 最近导入时间
    i_result = await db.execute(select(func.max(ImportRecord.created_at)))
    last_import_time = i_result.scalar()

    return ApiResponse.ok(data={
        "total_questions": total_questions,
        "total_subjects": total_subjects,
        "total_tags": total_tags,
        "last_import_time": last_import_time.isoformat() if last_import_time else None,
    })


@router.get("/by-type", response_model=ApiResponse)
async def get_stats_by_type(db: AsyncSession = Depends(get_db)):
    """按题型统计题目数量。

    Returns:
        [{"type": 1, "type_name": "单选题", "count": 10, "percentage": 25.0}, ...]
    """
    result = await db.execute(
        select(Question.type, func.count(Question.id))
        .group_by(Question.type)
        .order_by(Question.type)
    )
    rows = result.all()

    total = sum(row[1] for row in rows)
    data = [
        {
            "type": row[0],
            "type_name": TYPE_NAMES.get(row[0], "未知"),
            "count": row[1],
            "percentage": round(row[1] / total * 100, 1) if total else 0.0,
        }
        for row in rows
    ]

    # 补全没有数据的题型
    existing_types = {row[0] for row in rows}
    for t in range(1, 6):
        if t not in existing_types:
            data.append({"type": t, "type_name": TYPE_NAMES[t], "count": 0, "percentage": 0.0})

    data.sort(key=lambda x: x["type"])
    return ApiResponse.ok(data=data)


@router.get("/by-subject", response_model=ApiResponse)
async def get_stats_by_subject(
    limit: int = Query(default=None, ge=1, le=100, description="最多返回条数"),
    db: AsyncSession = Depends(get_db),
):
    """按科目统计题目数量（可按 limit 截取，配合前端 Top N 展示）。

    Returns:
        [{"subject_id": 1, "subject_name": "Python", "count": 5}, ...]
    """
    result = await db.execute(
        select(
            Question.subject_id,
            Subject.name,
            func.count(Question.id),
        )
        .join(Subject, Question.subject_id == Subject.id)
        .group_by(Question.subject_id, Subject.name)
        .order_by(func.count(Question.id).desc(), Subject.name, Question.subject_id)
    )
    rows = result.all()

    data = [
        {"subject_id": row[0], "subject_name": row[1], "count": row[2]}
        for row in rows
    ]
    if limit:
        data = data[:limit]
    return ApiResponse.ok(data=data)


@router.get("/by-difficulty", response_model=ApiResponse)
async def get_stats_by_difficulty(db: AsyncSession = Depends(get_db)):
    """按难度统计题目数量。

    Returns:
        [{"difficulty": 1, "difficulty_name": "容易", "label": "容易", "count": 3, "percentage": 15.0}, ...]
    """
    result = await db.execute(
        select(Question.difficulty, func.count(Question.id))
        .group_by(Question.difficulty)
        .order_by(Question.difficulty)
    )
    rows = result.all()

    total = sum(row[1] for row in rows)
    data = [
        {
            "difficulty": row[0],
            "difficulty_name": DIFFICULTY_NAMES.get(row[0], "未知"),
            "label": DIFFICULTY_NAMES.get(row[0], "未知"),
            "count": row[1],
            "percentage": round(row[1] / total * 100, 1) if total else 0.0,
        }
        for row in rows
    ]

    # 补全没有数据的难度级别
    existing = {row[0] for row in rows}
    for d in range(1, 6):
        if d not in existing:
            data.append({
                "difficulty": d,
                "difficulty_name": DIFFICULTY_NAMES[d],
                "label": DIFFICULTY_NAMES[d],
                "count": 0,
                "percentage": 0.0,
            })

    data.sort(key=lambda x: x["difficulty"])
    return ApiResponse.ok(data=data)


@router.get("/by-tag", response_model=ApiResponse)
async def get_stats_by_tag(
    limit: int = Query(default=10, ge=1, le=50),
    prefix: str | None = Query(default=None, pattern="^(知识点|章|节|专题)$",
                              description="按标签前缀过滤：知识点只统计『知识点:…』"),
    db: AsyncSession = Depends(get_db),
):
    """按标签统计题数 Top N。

    库里的标签混着「知识点:…」和「章:…」两种前缀（章节标签会与「章节 Top 10」重复），
    所以支持按前缀过滤，默认由前端只取知识点。
    同题多标签会各计一次，所以这里是「考点热度」而不是互斥分布。
    """
    stmt = (
        select(Tag.id, Tag.name, func.count(QuestionTag.question_id))
        .join(QuestionTag, QuestionTag.tag_id == Tag.id)
        .group_by(Tag.id, Tag.name)
        .order_by(func.count(QuestionTag.question_id).desc(), Tag.name, Tag.id)
        .limit(limit)
    )
    if prefix:
        stmt = stmt.where(or_(Tag.name.like(f'{prefix}:%'), Tag.name.like(f'{prefix}：%')))
    rows = (await db.execute(stmt)).all()
    return ApiResponse.ok(data=[
        {"tag_id": row[0], "tag_name": row[1], "count": row[2]} for row in rows
    ])


@router.get("/by-chapter", response_model=ApiResponse)
async def get_stats_by_chapter(
    limit: int = Query(default=10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
):
    """按章节统计题数 Top N。

    章节 = **叶子科目**（没有下级的节点）。带上级学科名，因为「图形的性质」这种章节名
    在不同学科下会重名。
    """
    children = (select(Subject.parent_id.label('pid'))
                .where(Subject.parent_id.isnot(None)).subquery())
    parent = aliased(Subject)
    rows = (await db.execute(
        select(Subject.id, Subject.name, parent.name, func.count(Question.id))
        .join(Question, Question.subject_id == Subject.id)
        .outerjoin(parent, parent.id == Subject.parent_id)
        .where(Subject.id.notin_(select(children.c.pid)))
        .group_by(Subject.id, Subject.name, parent.name)
        .order_by(func.count(Question.id).desc(), Subject.name, Subject.id)
        .limit(limit)
    )).all()
    return ApiResponse.ok(data=[
        {"subject_id": row[0], "subject_name": row[1], "parent_name": row[2], "count": row[3]}
        for row in rows
    ])


@router.get("/full", response_model=ApiResponse)
async def get_full_stats(db: AsyncSession = Depends(get_db)):
    """获取完整统计数据（概览 + 按题型 + 按科目 + 按难度）。"""
    # 概览
    q_result = await db.execute(select(func.count(Question.id)))
    s_result = await db.execute(select(func.count(Subject.id)))
    t_result = await db.execute(select(func.count(Tag.id)))
    i_result = await db.execute(select(func.max(ImportRecord.created_at)))
    last_import_time = i_result.scalar()

    overview = {
        "total_questions": q_result.scalar() or 0,
        "total_subjects": s_result.scalar() or 0,
        "total_tags": t_result.scalar() or 0,
        "last_import_time": last_import_time.isoformat() if last_import_time else None,
    }

    # 按题型
    type_result = await db.execute(
        select(Question.type, func.count(Question.id))
        .group_by(Question.type)
        .order_by(Question.type)
    )
    by_type_rows = type_result.all()
    type_total = sum(row[1] for row in by_type_rows)
    by_type = [
        {
            "type": row[0],
            "type_name": TYPE_NAMES.get(row[0], "未知"),
            "count": row[1],
            "percentage": round(row[1] / type_total * 100, 1) if type_total else 0.0,
        }
        for row in by_type_rows
    ]
    existing_types = {row[0] for row in by_type_rows}
    for t in range(1, 6):
        if t not in existing_types:
            by_type.append({"type": t, "type_name": TYPE_NAMES[t], "count": 0, "percentage": 0.0})
    by_type.sort(key=lambda x: x["type"])

    # 按科目
    subject_result = await db.execute(
        select(Question.subject_id, Subject.name, func.count(Question.id))
        .join(Subject, Question.subject_id == Subject.id)
        .group_by(Question.subject_id, Subject.name)
        .order_by(Subject.name, Question.subject_id)
    )
    by_subject = [
        {"subject_id": row[0], "subject_name": row[1], "count": row[2]}
        for row in subject_result.all()
    ]

    # 按难度
    diff_result = await db.execute(
        select(Question.difficulty, func.count(Question.id))
        .group_by(Question.difficulty)
        .order_by(Question.difficulty)
    )
    diff_rows = diff_result.all()
    diff_total = sum(row[1] for row in diff_rows)
    by_difficulty = [
        {
            "difficulty": row[0],
            "difficulty_name": DIFFICULTY_NAMES.get(row[0], "未知"),
            "label": DIFFICULTY_NAMES.get(row[0], "未知"),
            "count": row[1],
            "percentage": round(row[1] / diff_total * 100, 1) if diff_total else 0.0,
        }
        for row in diff_rows
    ]
    existing_diff = {row[0] for row in diff_rows}
    for d in range(1, 6):
        if d not in existing_diff:
            by_difficulty.append({
                "difficulty": d,
                "difficulty_name": DIFFICULTY_NAMES[d],
                "label": DIFFICULTY_NAMES[d],
                "count": 0,
                "percentage": 0.0,
            })
    by_difficulty.sort(key=lambda x: x["difficulty"])

    return ApiResponse.ok(data={
        "overview": overview,
        "by_type": by_type,
        "by_subject": by_subject,
        "by_difficulty": by_difficulty,
    })
