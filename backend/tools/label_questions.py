"""自动打标工具：先生成受控知识点词表，再给全库题目贴「知识点 + 章节」标签。

  python tools/label_questions.py --build-vocabulary            # 生成/补齐词表
  python tools/label_questions.py --apply --dry-run --show --limit 20
  python tools/label_questions.py --apply --only-unlabeled --concurrency 5

词表落在 app/services/topic_vocabulary.json（可人工编辑后直接复用）；打标只允许从
该章候选表里逐字挑词，模型新造的词进 extra 并随标签一起挂上，便于事后复核。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import logging
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from sqlalchemy import func, select  # noqa: E402

from app.models.question import Question  # noqa: E402
from app.models.subject import Subject  # noqa: E402
from app.models.tag import Tag  # noqa: E402
from app.services import topic_labeling as tl  # noqa: E402
from app.services.llm_client import LLMClient, LLMError  # noqa: E402

SYSTEM_PROMPT = '你是初中数学教研员，只输出 JSON，不解释。'


def make_client(args, model: str | None = None):
    """按本次会话提供的端点构造客户端；都没给就沿用项目配置。"""
    import os
    api_key = None
    if args.api_key_file:
        import yaml
        refs = (yaml.safe_load(open(args.api_key_file, encoding='utf-8').read()) or {}).get('refs') or {}
        api_key = refs.get(args.api_key_env)
        if not api_key:
            raise SystemExit(f'{args.api_key_file} 里没有 refs.{args.api_key_env}')
    elif os.environ.get(args.api_key_env):
        api_key = os.environ[args.api_key_env]
    if args.api_base or api_key or model:
        return LLMClient(api_key=api_key, api_base=args.api_base, model=model,
                         provider='openai')
    return LLMClient()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='知识点自动打标')
    parser.add_argument('--build-vocabulary', action='store_true', help='生成/补齐知识点词表')
    parser.add_argument('--apply', action='store_true', help='给题目打标签')
    parser.add_argument('--force', action='store_true', help='词表/标签已存在也重做')
    parser.add_argument('--only-unlabeled', action='store_true', help='只处理还没有任何标签的题')
    parser.add_argument('--subject', type=int, default=None, help='只处理某章（含子树）')
    parser.add_argument('--type', type=int, default=None)
    parser.add_argument('--limit', type=int, default=None)
    parser.add_argument('--batch-size', type=int, default=6)
    parser.add_argument('--concurrency', type=int, default=4)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--show', action='store_true')
    parser.add_argument('--model', default=None)
    # —— 本次会话提供的模型端点（不动项目 .env）——
    parser.add_argument('--api-base', default=None, help='OpenAI 兼容端点，默认用 .env 的 AI_API_BASE')
    parser.add_argument('--api-key-env', default='QWEN_TOKEN_PLAN_CN_API_KEY',
                        help='从环境变量取密钥；为空则回落到设置里的 AI_API_KEY')
    parser.add_argument('--api-key-file', default=None,
                        help='从 YAML 的 refs.<name> 读密钥（例如 D:/dsh-home/.credentials.yaml）')
    parser.add_argument('--no-thinking', action='store_true', help='要求模型关掉思考（enable_thinking=false）')
    parser.add_argument('--sleep', type=float, default=0.0, help='每批之间休眠秒数（限速）')
    parser.add_argument('--max-failures', type=int, default=5, help='连续失败多少批就停（0 = 不停）')
    return parser.parse_args()


def quiet() -> None:
    for name in ('sqlalchemy.engine', 'sqlalchemy.engine.Engine', 'sqlalchemy.pool'):
        logging.getLogger(name).setLevel(logging.WARNING)
    from app.database import engine
    engine.echo = False


async def chapter_rows(db) -> list[dict]:
    rows = (await db.execute(
        select(Subject.id, Subject.name, Subject.parent_id).order_by(Subject.id))).scalars()
    return rows


async def build_vocabulary(args) -> int:
    from app.database import async_session_factory
    vocabulary = {'generated_at': None, 'model': args.model, 'chapters': {}}
    if tl.VOCAB_PATH.exists():
        vocabulary = json.loads(tl.VOCAB_PATH.read_text(encoding='utf-8'))
        vocabulary.setdefault('chapters', {})
    client = make_client(args, args.model)
    async with async_session_factory() as db:
        subjects = (await db.execute(select(Subject).order_by(Subject.id))).scalars().all()
        by_id = {s.id: s for s in subjects}
        chapters = [s for s in subjects
                    if s.parent_id is not None and by_id.get(s.parent_id)
                    and by_id[s.parent_id].parent_id is not None]
        for chapter in chapters:
            key = str(chapter.id)
            if key in vocabulary['chapters'] and not args.force:
                continue
            samples = [row[0] for row in (await db.execute(
                select(Question.content).where(Question.subject_id == chapter.id)
                .order_by(Question.id).limit(6))).all()]
            grade = by_id[chapter.parent_id].name
            raw = await client.chat(tl.vocabulary_prompt(chapter.name, grade, samples),
                                    system_prompt=SYSTEM_PROMPT, temperature=0.2,
                                    max_tokens=800, timeout=120.0)
            try:
                points = tl.parse_vocabulary(raw)
            except tl.LabelError as exc:
                print(f'  词表生成失败 {chapter.name}: {exc}', flush=True)
                continue
            vocabulary['chapters'][key] = {'chapter': chapter.name, 'grade': grade,
                                           'points': points}
            print(f'  {grade} {chapter.name}: ' + '、'.join(points), flush=True)
    vocabulary['generated_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    vocabulary['model'] = args.model or vocabulary.get('model')
    tl.VOCAB_PATH.write_text(json.dumps(vocabulary, ensure_ascii=False, indent=1) + '\n',
                             encoding='utf-8')
    print(f'\n词表写入 {tl.VOCAB_PATH}（{len(vocabulary["chapters"])} 章）')
    print(f'模型用量: {client.usage_summary}')
    return 0


async def ensure_tag(db, cache: dict[str, Tag], name: str) -> Tag:
    if name in cache:
        return cache[name]
    tag = (await db.execute(select(Tag).where(Tag.name == name))).scalar_one_or_none()
    if tag is None:
        tag = Tag(name=name, created_at=datetime.now(timezone.utc).replace(tzinfo=None))
        db.add(tag)
        await db.flush()
    cache[name] = tag
    return tag


async def apply_labels(args) -> int:
    from app.database import async_session_factory
    vocabulary = tl.load_vocabulary()
    async with async_session_factory() as db:
        subjects = (await db.execute(select(Subject).order_by(Subject.id))).scalars().all()
        by_id = {s.id: s for s in subjects}
        stmt = select(Question).order_by(Question.id)
        if args.subject is not None:
            from app.services.subject_service import subtree_ids
            stmt = stmt.where(Question.subject_id.in_(await subtree_ids(db, args.subject)))
        if args.type is not None:
            stmt = stmt.where(Question.type == args.type)
        if args.only_unlabeled:
            stmt = stmt.where(~Question.tags.any())
        if args.limit:
            stmt = stmt.limit(args.limit)
        questions = list((await db.execute(stmt)).scalars().all())

    if not questions:
        print('没有需要打标的题目')
        return 0
    plan = []
    for question in questions:
        chapter = by_id.get(question.subject_id)
        if chapter is None:
            continue
        points = tl.chapter_points(vocabulary, chapter.id)
        if not points:
            continue
        plan.append({'id': question.id, 'chapter': chapter.name,
                     'chapter_id': chapter.id,
                     'grade': by_id[chapter.parent_id].name if chapter.parent_id else '',
                     'points': points, 'content': question.content or '',
                     'options': question.options_list})
    batch_size = max(1, min(10, args.batch_size))
    batches = [plan[i:i + batch_size] for i in range(0, len(plan), batch_size)]
    print(f'待打标 {len(plan)} 题 / {len(batches)} 批（batch={batch_size} '
          f'并发={args.concurrency} dry_run={args.dry_run}）', flush=True)

    client = make_client(args, args.model)
    extra_body = {'enable_thinking': False} if args.no_thinking else None
    semaphore = asyncio.Semaphore(max(1, args.concurrency))

    async def call(batch):
        """只把网络调用放进信号量；二分重试在信号量外面，否则并发 1 时会自我死锁。"""
        async with semaphore:
            if args.sleep:
                await asyncio.sleep(args.sleep)
            return await asyncio.wait_for(
                client.chat(tl.label_prompt(batch), system_prompt=SYSTEM_PROMPT,
                            temperature=0.0, max_tokens=2048, timeout=90.0,
                            extra_body=extra_body), timeout=100)

    async def run(batch, depth: int = 0):
        expected = {item['id']: item['points'] for item in batch}
        started = time.monotonic()
        try:
            parsed = tl.parse_labels(await call(batch), expected)
            print(f'  ← 批 {batch[0]["id"]}…{batch[-1]["id"]} 完成 '
                  f'{time.monotonic() - started:.1f}s', flush=True)
            return [(batch, parsed)]
        except (tl.LabelError, LLMError, asyncio.TimeoutError) as exc:
            print(f'  ! 批 {batch[0]["id"]}…{batch[-1]["id"]} 失败 '
                  f'{type(exc).__name__}: {str(exc)[:80]}', flush=True)
            if len(batch) > 1 and depth < 4:
                middle = len(batch) // 2
                return (await run(batch[:middle], depth + 1)
                        + await run(batch[middle:], depth + 1))
            return [(batch, exc)]

    tagged = skipped = failed = 0
    failed_batches = 0
    extras: Counter[str] = Counter()
    done = 0
    async with async_session_factory() as db:
        cache: dict[str, Tag] = {}
        # 逐批落库：1290 批全收集完再写会让中间 40 分钟没有任何结果，进程一断全丢。
        for coro in asyncio.as_completed([run(b) for b in batches]):
            segments = await coro
            for batch, result in segments:
                done += 1
                if isinstance(result, Exception):
                    failed += len(batch)
                    failed_batches += 1
                    print(f'  批次失败 {batch[0]["id"]}…{batch[-1]["id"]}: '
                          f'{type(result).__name__}: {result}', flush=True)
                    continue
                names = {item['id']: item for item in batch}
                for label in result:
                    item = names[label.qid]
                    for word in label.extra:
                        extras[word] += 1
                    if args.show or args.dry_run:
                        print(f'  {label.qid} [{item["chapter"]}] '
                              + '、'.join(label.all_points), flush=True)
                    if args.dry_run:
                        tagged += 1
                        continue
                    from sqlalchemy.orm import selectinload
                    question = (await db.execute(select(Question).where(
                        Question.id == label.qid).options(
                        selectinload(Question.tags)))).scalar_one()
                    existing = {tag.id for tag in question.tags}
                    added = 0
                    for name in tl.tag_names(item['chapter'], label.all_points):
                        tag = await ensure_tag(db, cache, name)
                        if tag.id not in existing:
                            question.tags.append(tag)
                            existing.add(tag.id)
                            added += 1
                    if added:
                        tagged += 1
                    else:
                        skipped += 1
            # 逐批提交：每批之间要等模型（几秒），事务开着就会把 SQLite 写锁占满整段时间，
            # 后端与其它写操作全部被挡（实测一次 4 分钟的等待把库锁死）。
            if not args.dry_run and done % 5 == 0:
                await db.commit()
                cache.clear()   # 提交后 ORM 对象过期，缓存必须清掉
            if args.max_failures and failed_batches >= args.max_failures:
                print(f'  连续/累计失败 {failed_batches} 批，按 --max-failures 停机', flush=True)
                break
            if done % 5 == 0 or done == len(batches):
                print(f'  进度 {done}/{len(batches)} 打标 {tagged} 跳过 {skipped} '
                      f'失败 {failed}', flush=True)
        if not args.dry_run:
            await db.commit()

    print('\n结果：')
    print(f'  打标 {tagged} · 跳过 {skipped} · 失败 {failed}')
    if extras:
        print('  模型自造词（进 extra，建议复核）: ' +
              '、'.join(f'{word}×{count}' for word, count in extras.most_common(10)))
    print(f'  模型用量: {client.usage_summary}')
    return 0 if failed == 0 else 1


async def main() -> int:
    args = parse_args()
    quiet()
    # 卡死时把当时的调用栈打到 stderr：这类"日志停在某一批"的问题不能靠猜。
    import faulthandler
    faulthandler.dump_traceback_later(180, repeat=True)
    if args.model:
        from app.config import settings
        settings.AI_MODEL = args.model
    if args.build_vocabulary:
        return await build_vocabulary(args)
    if args.apply:
        return await apply_labels(args)
    print('请指定 --build-vocabulary 或 --apply')
    return 2


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main()))
