"""按台账文件批量合并标签（先预演，再决定是否执行）。

台账是人（或模型）审过的清单，格式一行一对：

    - 目标标签(题数) ← 来源标签(题数) ｜ 合并理由

工具做三件事：
1. **解析并解析到真库**：台账里的名字既可以带「知识点:」前缀，也可以不带；统一按
   `tag_governance.normalize` 归一化后再找标签，找不到就是 `missing`；
2. **预演冲突**：同一个来源要并进两个不同目标、来源与目标是同一个标签，都会被单独列出，
   不静默挑一个执行；
3. **执行**：逐条调用 `tag_governance.merge`（同一套搬题 + 台账 + 可撤销），
   每合并一条就提交一次，失败停在原地而不是留下半截。

用法（在 backend 目录）：

    ./venv/Scripts/python.exe tools/tag_merge_ledger.py --ledger ../../tmp/review/merge_deferred.md --dry-run
    ./venv/Scripts/python.exe tools/tag_merge_ledger.py --ledger ../../tmp/review/merge_deferred.md --apply
    ./venv/Scripts/python.exe tools/tag_merge_ledger.py --ledger ... --apply --skip-conflicts
"""
from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import tag_governance  # noqa: E402
from app.services.tag_governance import TagUsage  # noqa: E402

LINE = re.compile(
    r'^\s*[-*]\s*(?P<target>.+?)\s*\((?P<target_count>\d+)\)\s*←\s*'
    r'(?P<source>.+?)\s*\((?P<source_count>\d+)\)\s*(?:[｜|]\s*(?P<reason>.*))?$')


@dataclass
class LedgerPair:
    target: str
    source: str
    target_count: int | None = None
    source_count: int | None = None
    reason: str = ''
    line_no: int = 0


@dataclass
class Action:
    pair: LedgerPair
    source: TagUsage
    target: TagUsage


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    conflicts: list[tuple[LedgerPair, str]] = field(default_factory=list)
    missing: list[tuple[LedgerPair, str]] = field(default_factory=list)
    self_merges: list[LedgerPair] = field(default_factory=list)

    def summary(self) -> dict:
        return {'actions': len(self.actions), 'conflicts': len(self.conflicts),
                'missing': len(self.missing), 'self_merges': len(self.self_merges)}


def parse_ledger(text: str) -> list[LedgerPair]:
    pairs: list[LedgerPair] = []
    for index, raw in enumerate(text.splitlines(), start=1):
        match = LINE.match(raw.strip())
        if not match:
            continue
        pairs.append(LedgerPair(
            target=match.group('target').strip(),
            source=match.group('source').strip(),
            target_count=int(match.group('target_count')),
            source_count=int(match.group('source_count')),
            reason=(match.group('reason') or '').strip(),
            line_no=index,
        ))
    return pairs


def build_plan(usages: list[TagUsage], pairs: list[LedgerPair]) -> Plan:
    """把台账解析成可执行计划，并把冲突/缺失/自合并分开列出。"""
    by_norm: dict[str, list[TagUsage]] = defaultdict(list)
    for tag in usages:
        by_norm[tag_governance.normalize(tag.name)].append(tag)

    def resolve(name: str) -> tuple[TagUsage | None, str]:
        found = by_norm.get(tag_governance.normalize(name), [])
        if len(found) == 1:
            return found[0], 'ok'
        if not found:
            return None, '台账里的标签在库里找不到'
        return None, '归一化后对应多个标签：' + '、'.join(tag.name for tag in found)

    plan = Plan()
    targets_of: dict[str, list[str]] = defaultdict(list)
    resolved: list[tuple[LedgerPair, TagUsage, TagUsage]] = []
    for pair in pairs:
        source, source_state = resolve(pair.source)
        target, target_state = resolve(pair.target)
        if source is None or target is None:
            plan.missing.append((pair, source_state if source is None else target_state))
            continue
        if source.id == target.id:
            plan.self_merges.append(pair)
            continue
        resolved.append((pair, source, target))
        targets_of[source.name].append(target.name)

    conflicting = {name for name, targets in targets_of.items() if len(set(targets)) > 1}
    for pair, source, target in resolved:
        if source.name in conflicting:
            plan.conflicts.append((pair, '同一个来源要并进多个目标：' + '、'.join(sorted(set(targets_of[source.name])))))
            continue
        plan.actions.append(Action(pair=pair, source=source, target=target))
    return plan


async def execute(db, actions: list[Action], *, commit: bool = False) -> list[dict]:
    """逐条合并；返回每条的结果（含搬走的题数）。

    `commit=True` 时每合并一条就提交（命令行用，失败停在原地不留半截）；
    测试里不提交，由调用方的事务决定去留。
    """
    results = []
    for action in actions:
        outcome = await tag_governance.merge(db, action.source.id, action.target.id)
        if commit:
            await db.commit()
        results.append({'source': action.source.name, 'target': action.target.name, **outcome})
    return results


def print_plan(plan: Plan, limit: int = 12) -> None:
    print(f'可执行 {len(plan.actions)} 条 · 冲突 {len(plan.conflicts)} 条 · 找不到 {len(plan.missing)} 条 · 自合并 {len(plan.self_merges)} 条')
    for action in plan.actions:
        print(f'  {action.source.name} ({action.source.count}) → {action.target.name} ({action.target.count})')
    for pair, why in plan.conflicts[:limit]:
        print(f'  [冲突] {pair.source} → {pair.target}：{why}')
    for pair, why in plan.missing[:limit]:
        print(f'  [缺失] {pair.source} → {pair.target}：{why}')
    for pair in plan.self_merges[:limit]:
        print(f'  [自合并] {pair.source} → {pair.target}')


async def run(ledger: Path, apply: bool, skip_conflicts: bool) -> dict:
    from app.database import async_session_factory
    from app.services.tag_cache import tag_cache

    pairs = parse_ledger(ledger.read_text(encoding='utf-8'))
    async with async_session_factory() as db:
        usages = await tag_governance.usages(db)
        plan = build_plan(usages, pairs)
        print_plan(plan)
        result = {'parsed': len(pairs), **plan.summary()}
        if not apply:
            print('\n（预演：没有写库。确认后用 --apply 执行。）')
            return result
        executed = await execute(db, plan.actions, commit=True)
        if executed:
            tag_cache.changed(db)
            await db.commit()
        moved = sum(item['moved'] for item in executed)
        result['executed'] = len(executed)
        result['moved'] = moved
        print(f'\n已执行 {len(executed)} 条，共搬动 {moved} 道题的标签关联；每条都写进了 tag_merge_logs，可在「标签 → 合并记录」撤销。')
        if skip_conflicts and plan.conflicts:
            print(f'跳过了 {len(plan.conflicts)} 条冲突（同一个来源要并进多个目标）。')
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='按台账文件合并标签（默认只预演）')
    parser.add_argument('--ledger', required=True, type=Path)
    parser.add_argument('--apply', action='store_true', help='真正写库；不加（或给 --dry-run）就是预演')
    parser.add_argument('--dry-run', action='store_true', help='只预演，不写库（默认行为）')
    parser.add_argument('--skip-conflicts', action='store_true', help='有冲突时继续执行其余条目')
    args = parser.parse_args(argv)
    if not args.ledger.is_file():
        print(f'台账文件不存在：{args.ledger}', file=sys.stderr)
        return 2
    result = asyncio.run(run(args.ledger, args.apply, args.skip_conflicts))
    if args.apply and result.get('conflicts'):
        print('存在冲突条目：请先处理（改台账或加 --skip-conflicts）。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
