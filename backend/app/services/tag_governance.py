"""标签治理：找「疑似同一个标签」的候选，并支持合并与撤销。

为什么先做「候选 + 人工确认」而不是自动合并：库里 953 个标签，名字形如
`知识点:角平分线的性质`、`章:12 全等三角形`，前缀不同、含义可能不同；自动合并一旦错，
题目上的标签就静默改了。所以这里只提供**证据**（归一化后同名 / 高度相似 + 各有多少题），
合并与撤销都是显式动作，且每次合并留台账。
"""
from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.question import Question
from app.models.question_tag import QuestionTag
from app.models.tag import Tag
from app.models.tag_merge import TagMergeLog

#: 这些前缀只是分类标记，不参与「是不是同一个标签」的判断
PREFIX = re.compile(r'^\s*(知识点|章节|章|节|专题|考点|模块)\s*[:：]\s*')
PUNCT = re.compile(r'[\s（）()【】\[\]·、，,。.；;:：\-—_/\\|]+')
#: 相似度阈值：低于这个值人工看一眼就知道不是同一个词
SIMILARITY = 0.88
#: 长度差太大的一律不比较（既省时间，也避开「函数」vs「函数的综合应用」这类包含关系）
MAX_LENGTH_GAP = 4


def normalize(name: str) -> str:
    """去掉分类前缀、空白与标点，用于判断「归一化后是不是同一个」。"""
    return PUNCT.sub('', PREFIX.sub('', name)).casefold()


def _family(name: str) -> str:
    match = PREFIX.match(name)
    return match.group(1) if match else ''


@dataclass
class TagUsage:
    id: int
    name: str
    count: int


@dataclass
class Candidate:
    source: TagUsage
    target: TagUsage
    reason: str          # same_name | similar
    score: float

    def as_dict(self) -> dict:
        return {
            'source': {'id': self.source.id, 'name': self.source.name, 'count': self.source.count},
            'target': {'id': self.target.id, 'name': self.target.name, 'count': self.target.count},
            'reason': self.reason,
            'score': round(self.score, 3),
        }


async def usages(db: AsyncSession) -> list[TagUsage]:
    """每个标签当前挂了多少题（没有题目的标签也算，它们是「可以删」的候选）。"""
    rows = (await db.execute(
        select(Tag.id, Tag.name, func.count(QuestionTag.question_id))
        .outerjoin(QuestionTag, QuestionTag.tag_id == Tag.id)
        .group_by(Tag.id, Tag.name)
    )).all()
    return [TagUsage(id=row[0], name=row[1], count=int(row[2] or 0)) for row in rows]


def find_candidates(tags: list[TagUsage]) -> list[Candidate]:
    """归一化同名优先，其次同一分类家族内的高度相似。"""
    by_key: dict[str, list[TagUsage]] = {}
    for tag in tags:
        key = normalize(tag.name)
        if key:
            by_key.setdefault(key, []).append(tag)

    candidates: list[Candidate] = []
    claimed: set[int] = set()
    for group in by_key.values():
        if len(group) < 2:
            continue
        # 留题多的那个当目标；数量相同取名字更短的（通常更干净）
        ordered = sorted(group, key=lambda tag: (-tag.count, len(tag.name), tag.id))
        target = ordered[0]
        for source in ordered[1:]:
            candidates.append(Candidate(source=source, target=target, reason='same_name', score=1.0))
            claimed.update({source.id, target.id})

    # 相似：按 (分类家族, 归一化首字) 分桶 + 长度差过滤，避免 953² 全量比较
    buckets: dict[tuple[str, str], list[tuple[str, TagUsage]]] = {}
    for tag in tags:
        if tag.id in claimed:
            continue
        key = normalize(tag.name)
        if len(key) < 3:
            continue
        buckets.setdefault((_family(tag.name), key[0]), []).append((key, tag))

    for bucket in buckets.values():
        if len(bucket) < 2:
            continue
        bucket.sort(key=lambda item: (len(item[0]), item[1].name))
        for index, (left_key, left) in enumerate(bucket):
            for right_key, right in bucket[index + 1:]:
                if len(right_key) - len(left_key) > MAX_LENGTH_GAP:
                    break
                if left_key == right_key:
                    continue
                score = difflib.SequenceMatcher(None, left_key, right_key).ratio()
                if score < SIMILARITY:
                    continue
                source, target = (left, right) if left.count <= right.count else (right, left)
                candidates.append(Candidate(source=source, target=target, reason='similar', score=score))

    candidates.sort(key=lambda item: (-item.score, -item.source.count, item.source.name))
    return candidates


def _log_dict(log: TagMergeLog) -> dict:
    source_ids = json.loads(log.source_question_ids or '[]')
    # 空数组既可能是新操作的空源，也可能是旧台账缺失完整快照。
    # 没有额外的来源证据时不能承诺完整恢复，包括 moved_count=0 的历史全交集。
    restore_ids = source_ids or json.loads(log.question_ids or '[]')
    return {
        'id': log.id,
        'source_tag_id': log.source_tag_id,
        'source_name': log.source_name,
        'target_tag_id': log.target_tag_id,
        'target_name': log.target_name,
        'moved_count': log.moved_count,
        'restore_scope': 'source_snapshot' if source_ids else 'recorded_only',
        'restore_count': len(restore_ids),
        'created_at': log.created_at.isoformat() if log.created_at else None,
        'undone_at': log.undone_at.isoformat() if log.undone_at else None,
    }


async def merge(db: AsyncSession, source_id: int, target_id: int, actor_id: int | None = None) -> dict:
    """把 source 的所有题目关联搬到 target，删除 source，并写台账。"""
    if source_id == target_id:
        raise BadRequestError('不能把标签合并到它自己')
    source = await db.get(Tag, source_id)
    target = await db.get(Tag, target_id)
    if source is None or target is None:
        raise NotFoundError('标签不存在')

    source_ids = set((await db.execute(
        select(QuestionTag.question_id).where(QuestionTag.tag_id == source_id))).scalars().all())
    target_ids = set((await db.execute(
        select(QuestionTag.question_id).where(QuestionTag.tag_id == target_id))).scalars().all())
    to_move = sorted(source_ids - target_ids)
    if to_move:
        await db.execute(QuestionTag.__table__.insert(),
                         [{'question_id': qid, 'tag_id': target_id} for qid in to_move])
    # 关联行用 Core 语句删，删标签也走 Core：若让 ORM 删 Tag，它会按关系再删一遍关联行，
    # 与上面的 DELETE 撞车抛 StaleDataError（"expected to delete 1 row(s)"）。
    source_name = source.name
    await db.execute(delete(QuestionTag).where(QuestionTag.tag_id == source_id))
    db.expunge(source)
    await db.execute(delete(Tag).where(Tag.id == source_id))
    log = TagMergeLog(source_tag_id=source_id, source_name=source_name,
                      target_tag_id=target_id, target_name=target.name,
                      # 差集只够说明「搬了哪些」；撤销要的是合并前 source 的完整集合，
                      # 否则与 target 重叠的题（不需要搬）会永久丢掉 source 侧标签。
                      question_ids=json.dumps(to_move),
                      source_question_ids=json.dumps(sorted(source_ids)),
                      moved_count=len(to_move), actor_id=actor_id)
    db.add(log)
    await db.flush()
    return {'log': _log_dict(log), 'moved': len(to_move)}


async def undo(db: AsyncSession, log_id: int) -> dict:
    """按台账把 source 标签和它合并前挂过的所有题号原样恢复。"""
    log = await db.get(TagMergeLog, log_id)
    if log is None:
        raise NotFoundError('合并记录不存在')
    if log.undone_at is not None:
        raise ConflictError('这次合并已经撤销过了')
    if await db.scalar(select(Tag.id).where(Tag.name == log.source_name)) is not None:
        raise ConflictError(f'标签「{log.source_name}」已存在，无法撤销')

    tag = Tag(name=log.source_name)
    db.add(tag)
    await db.flush()
    # 新台账按完整源题号恢复；列加入之前的历史台账只有差集，退回旧行为——
    # 那种情况下与目标重叠的题无法仅凭台账恢复，需另据合并前备份核对回填。
    recorded = json.loads(log.source_question_ids or '[]')
    ids = recorded or json.loads(log.question_ids or '[]')
    restored = []
    for qid in ids:
        exists = await db.scalar(select(Question.id).where(Question.id == qid))
        if exists is None:
            continue
        duplicate = await db.scalar(select(QuestionTag.question_id).where(
            QuestionTag.question_id == qid, QuestionTag.tag_id == tag.id))
        if duplicate is None:
            restored.append({'question_id': qid, 'tag_id': tag.id})
    if restored:
        await db.execute(QuestionTag.__table__.insert(), restored)
    log.undone_at = datetime.now(timezone.utc).replace(tzinfo=None)
    await db.flush()
    return {'tag_id': tag.id, 'name': tag.name, 'restored': len(restored), 'log': _log_dict(log)}


async def recent_merges(db: AsyncSession, limit: int = 20, offset: int = 0) -> list[dict]:
    rows = (await db.execute(
        select(TagMergeLog).order_by(TagMergeLog.created_at.desc(), TagMergeLog.id.desc())
        .offset(offset).limit(limit)
    )).scalars().all()
    return [_log_dict(log) for log in rows]
