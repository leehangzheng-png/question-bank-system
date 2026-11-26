"""批次计划器：只读文件名与容器魔数，按来源版本策略给出每份的归宿。

设计约束（spec §4.3 + 用户决定）：
  * **绝不双份都入**：同族（同目录 + 去掉版本标记的文件名）内同时存在解析版与原卷版时，
    默认 `analysis_only` 只保留解析版，原卷版记 `skip_version`。
  * **族内只有一个版本时不得整件丢弃**：只有原卷版的族仍 `include`，其答案缺失由
    逐行台账（Task 4）处理，而不是让文件消失。
  * **不深剖内容**：容器判定复用产品侧 `corpus_preflight.classify_container`（魔数优先，
    扩展名与魔数不一致即判不支持），题数/公式/图片预算属预检与执行阶段，不在这里。
  * `.doc` 不在 P3 范围（用户 2026-11-11 决定）：记 `skip_container`，不进执行队列。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.services.corpus_preflight import classify_container, file_digest

POLICIES = ('analysis_only', 'paper_only', 'pair_merge')
# 语料实测：原卷版 267 / 解析版 260 / 教师版 37 / 学生版 1；"答案版/学生用卷"是同族写法。
VERSION_PATTERNS: dict[str, tuple[re.Pattern, ...]] = {
    'analysis': (re.compile(r'[（(【\[]\s*(?:解析版|答案版|教师版|教师用卷?)\s*[）)】\]]'),),
    'paper': (re.compile(r'[（(【\[]\s*(?:原卷版|学生版|学生用卷?)\s*[）)】\]]'),),
}
_VERSION_TOKEN = re.compile(r'[（(【\[]\s*(?:解析版|答案版|教师版|教师用卷?|原卷版|学生版|学生用卷?)\s*[）)】\]]')
# 产品可直接读取的容器；.doc 需先转换，本轮不纳入。
_PLANNABLE_CONTAINERS = frozenset({'docx', 'pdf'})

DECISIONS = ('include', 'skip_version', 'pair_target', 'skip_container', 'duplicate_bytes')


@dataclass(frozen=True)
class PlannedItem:
    rel_path: str
    abs_path: str
    sha256: str
    size_bytes: int
    container: str
    policy_decision: str
    paired_with: str | None = None


def version_of(rel_path: str) -> str | None:
    """文件名里的版本归属：analysis / paper / None。"""
    stem = Path(rel_path).stem
    for family, patterns in VERSION_PATTERNS.items():
        if any(pattern.search(stem) for pattern in patterns):
            return family
    return None


def family_key(rel_path: str) -> tuple[str, str]:
    """同族键 = 父目录 + 去掉版本标记的文件名（版本标记不参与族名）。"""
    path = Path(rel_path)
    return (path.parent.as_posix(), _VERSION_TOKEN.sub('', path.stem))


def plan_batch(corpus_root: Path, *, patterns: tuple[str, ...],
               source_version_policy: str = 'analysis_only') -> list[PlannedItem]:
    """把目录变成有序、可断点续跑的批次清单；对语料只读。"""
    if source_version_policy not in POLICIES:
        raise ValueError(
            f'source_version_policy 只能是 {"/".join(POLICIES)} 之一，收到 {source_version_policy!r}')

    root = Path(corpus_root)
    paths: set[Path] = set()
    for pattern in patterns:
        paths.update(matched for matched in root.rglob(pattern) if matched.is_file())

    prepared: list[tuple[str, str, str, int, str, bool]] = []
    for path in sorted(paths, key=lambda item: item.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        container, supported = classify_container(path)
        plannable = supported and container in _PLANNABLE_CONTAINERS
        prepared.append((rel, str(path), file_digest(path), path.stat().st_size,
                         container, plannable))

    families: dict[tuple[str, str], dict[str, list[str]]] = {}
    seen_digest: dict[str, str] = {}
    duplicate_of: dict[str, str] = {}
    for rel, _abs, sha, _size, _container, plannable in prepared:
        if not plannable:
            continue
        # 同一批次里两份逐字节相同的原件不是"两份题"，而是一份题 + 一份副本：
        # 台账唯一键 (batch_id, sha256) 会直接拒绝两行同摘要，所以在这里聚合。
        if sha in seen_digest:
            duplicate_of[rel] = seen_digest[sha]
            continue
        seen_digest[sha] = rel
        families.setdefault(family_key(rel), {}).setdefault(version_of(rel) or 'plain', []).append(rel)

    chosen: dict[str, tuple[str, str | None]] = {}
    for members in families.values():
        analysis, paper = members.get('analysis', []), members.get('paper', [])
        # 没有任何版本标记的文件（语料里占多数）本身就是唯一来源，必须原样保留。
        for rel in members.get('plain', []):
            chosen[rel] = ('include', None)
        for rel in analysis:
            chosen[rel] = ('skip_version' if source_version_policy == 'paper_only' and paper
                           else 'include', None)
        for rel in paper:
            if not analysis:
                chosen[rel] = ('include', None)
            elif source_version_policy == 'analysis_only':
                chosen[rel] = ('skip_version', None)
            elif source_version_policy == 'pair_merge':
                chosen[rel] = ('pair_target', analysis[0] if len(analysis) == 1 else None)
            else:  # paper_only：解析版让位给原卷版
                chosen[rel] = ('include', None)

    items: list[PlannedItem] = []
    for rel, abs_path, sha256, size_bytes, container, plannable in prepared:
        if not plannable:
            items.append(PlannedItem(rel, abs_path, sha256, size_bytes, container,
                                     'skip_container', None))
            continue
        if rel in duplicate_of:
            items.append(PlannedItem(rel, abs_path, sha256, size_bytes, container,
                                     'duplicate_bytes', duplicate_of[rel]))
            continue
        decision, partner = chosen[rel]
        items.append(PlannedItem(rel, abs_path, sha256, size_bytes, container, decision, partner))
    return items
