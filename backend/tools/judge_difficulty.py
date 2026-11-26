"""按《题目认知负荷判档法 v2.4》给题库里的题重新判档。

用法：
  python tools/judge_difficulty.py --limit 20 --dry-run        # 只看结果不写库
  python tools/judge_difficulty.py --only-unjudged --concurrency 4
  python tools/judge_difficulty.py --subject 22 --type 5 --limit 50

判档只改 questions.difficulty（1–5 星，展示用）并写 question_difficulty_assessments
（四维分、总分、保底、档位、依据、旧星级）。模型只给维度分，档位与星级由
app/services/difficulty_rubric.py 计算，模型自报的档位一律不采信。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from sqlalchemy import select  # noqa: E402

from app.models.difficulty_assessment import DifficultyAssessment  # noqa: E402
from app.models.question import Question  # noqa: E402
from app.services import difficulty_service as service  # noqa: E402
from app.services.difficulty_rubric import RubricError  # noqa: E402
from app.services.llm_client import LLMClient, LLMError  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='认知负荷判档 v2.4 批量执行器')
    parser.add_argument('--limit', type=int, default=None, help='最多判多少题（默认全部）')
    parser.add_argument('--offset', type=int, default=0, help='从第几题开始（按 id 升序）')
    parser.add_argument('--subject', type=int, default=None, help='只看某个科目（含子树）')
    parser.add_argument('--type', type=int, default=None, help='只看某个题型 1–5')
    parser.add_argument('--only-unjudged', action='store_true',
                        help='跳过已经判过且题干没变的题')
    parser.add_argument('--batch-size', type=int, default=8, help='每次调用判几题（≤12）')
    parser.add_argument('--concurrency', type=int, default=4, help='同时在飞的请求数')
    parser.add_argument('--dry-run', action='store_true', help='只打印结果，不写库')
    parser.add_argument('--model', default=None, help='覆盖 AI_MODEL')
    parser.add_argument('--show', action='store_true', help='逐题打印维度分与判档依据')
    return parser.parse_args()


async def load_questions(args) -> list[Question]:
    from app.database import async_session_factory
    async with async_session_factory() as db:
        stmt = select(Question).order_by(Question.id)
        if args.type is not None:
            stmt = stmt.where(Question.type == args.type)
        if args.subject is not None:
            from app.services.subject_service import subtree_ids
            ids = await subtree_ids(db, args.subject)
            stmt = stmt.where(Question.subject_id.in_(ids))
        if args.offset:
            stmt = stmt.offset(args.offset)
        if args.limit:
            stmt = stmt.limit(args.limit)
        questions = list((await db.execute(stmt)).scalars().all())
        if not args.only_unjudged:
            return questions
        rows = (await db.execute(select(DifficultyAssessment))).scalars().all()
        known = {row.question_id: row.source_hash for row in rows}
        return [q for q in questions
                if known.get(q.id) != service.source_hash(q) or known.get(q.id) is None]


async def judge_batch(client, ids: list[int], model: str | None):
    """按 id 重新读一批题（避免跨会话持有 ORM 对象），返回 (ids, assessments)。"""
    from app.database import async_session_factory
    async with async_session_factory() as db:
        questions = list((await db.execute(
            select(Question).where(Question.id.in_(ids)).order_by(Question.id))).scalars().all())
    if not questions:
        return ids, []
    assessments = await service.judge_group(client, questions)
    return ids, assessments


async def main() -> int:
    args = parse_args()
    import logging
    for name in ('sqlalchemy.engine', 'sqlalchemy.engine.Engine', 'sqlalchemy.pool'):
        logging.getLogger(name).setLevel(logging.WARNING)
    from app.database import engine as db_engine
    db_engine.echo = False  # 长期跑批不需要把每条 SQL 写进日志
    if args.model:
        from app.config import settings
        settings.AI_MODEL = args.model
    questions = await load_questions(args)
    if not questions:
        print('没有需要判档的题目')
        return 0
    ids = [q.id for q in questions]
    batch_size = max(1, min(12, args.batch_size))
    batches = [ids[i:i + batch_size] for i in range(0, len(ids), batch_size)]
    print(f'待判 {len(ids)} 题 / {len(batches)} 批；batch={batch_size} 并发={args.concurrency} '
          f'dry_run={args.dry_run}', flush=True)

    client = LLMClient()
    semaphore = asyncio.Semaphore(max(1, args.concurrency))

    async def run(batch_ids, depth: int = 0):
        """返回若干段 (ids, assessments|异常)。整批不合契约就二分重试，把坏题孤立出来。"""
        async with semaphore:
            try:
                ids, assessments = await judge_batch(client, batch_ids, args.model)
                return [(ids, assessments)]
            except (RubricError, LLMError) as exc:
                if len(batch_ids) > 1 and depth < 4:
                    middle = len(batch_ids) // 2
                    left = await run(batch_ids[:middle], depth + 1)
                    right = await run(batch_ids[middle:], depth + 1)
                    return left + right
                # 单题仍然不合契约：如实记失败，绝不猜一个分数进库。
                return [(batch_ids, exc)]

    levels: Counter[str] = Counter()
    skipped = failed = written = 0
    from app.database import async_session_factory
    segments = []
    for coro in asyncio.as_completed([run(b) for b in batches]):
        segments.extend(await coro)

    async with async_session_factory() as db:
        for index, (batch_ids, result) in enumerate(segments, 1):
            if isinstance(result, Exception):
                failed += len(batch_ids)
                print(f'  批次失败 {batch_ids[:1]}…{batch_ids[-1:]}: '
                      f'{type(result).__name__}: {result}', flush=True)
                continue
            by_id = {a.qid: a for a in result}
            for qid in batch_ids:
                assessment = by_id.get(qid)
                if assessment is None:
                    continue
                if args.dry_run:
                    from app.services.difficulty_rubric import decide
                    decision = decide(assessment) if not assessment.skip_reason else None
                else:
                    question = await db.get(Question, qid)
                    if question is None:
                        continue
                    decision = await service.save(db, question, assessment, model=args.model)
                if decision is None:
                    skipped += 1
                    print(f'  跳过 {qid}: {assessment.skip_reason}', flush=True)
                else:
                    written += 1
                    levels[decision.level] += 1
                    if args.show:
                        print(f'  {qid} T={decision.total} '
                              f'B{assessment.b}C{assessment.c}D{assessment.d}E{assessment.e} '
                              f'kp={assessment.knowledge_points} '
                              f'floor={decision.k_floor or "-"} → {decision.level}'
                              f'({decision.stars}★) {decision.basis or ""}', flush=True)
            if not args.dry_run and index % 20 == 0:
                await db.commit()
            if index % 10 == 0 or index == len(segments):
                print(f'  进度 {index}/{len(segments)} 已判 {written} 跳过 {skipped} '
                      f'失败 {failed}', flush=True)
        if not args.dry_run:
            await db.commit()

    print('\n结果：')
    print(f'  写入/判定 {written} · 跳过 {skipped} · 失败 {failed}')
    for level in ('基础', '提升', '综合', '拔高'):
        print(f'  {level}: {levels.get(level, 0)}')
    print(f'  模型调用用量: {client.usage_summary}')
    return 0 if failed == 0 else 1


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
